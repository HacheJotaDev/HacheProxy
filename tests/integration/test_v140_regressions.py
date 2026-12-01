"""Regresiones v1.4.0 — corrección integral de errores comerciales.

Sin cobros, transferencias ni aprovisionamientos reales: todo contra los
simuladores, que desde v1.4.0 reproducen las respuestas OFICIALES.

- BUG-01: costes ausentes/nulos NUNCA se interpretan como $0.00; precio
  pendiente de verificar; unitario vs total.
- BUG-02: informe de costos completo (yourCostCents, listCents, cantidades,
  variaciones país/periodo).
- BUG-03: retirados fuera de menús sin romper claves foráneas; paginación.
- BUG-04: monedas — formas reales de respuesta, vacío ≠ error, diagnóstico.
- BUG-05: mínimos y precisión monetaria; moneda y red identificadas.
- BUG-06: pedidos antiguos — limpieza administrativa auditada.
- Consistencia: un saldo no se compromete dos veces (reserva).
- Aislamiento: el cliente de NOWPayments nunca toca ajustes de la cuenta
  (compartida con otros proyectos, p. ej. BotUlp).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.bot.handlers.admin_ops import CATALOG_PAGE_SIZE  # noqa: F401 — constante del panel
from app.db.models import AuditLog
from app.integrations.hproxy.client import HProxyClient
from app.integrations.hproxy.schemas import CostReportRow
from app.integrations.nowpayments.client import NowPaymentsClient
from app.integrations.nowpayments.schemas import NpError
from app.money import currency_label, decimal_to_cents
from app.services.orders import QuantityError
from app.services.payments import ProviderBalanceError
from app.services.pricing import PricingError
from tests.conftest import make_user, seed_catalog
from tests.integration.tg_client import make_client

ADMIN_TG = 999


# ============================================================ BUG-01: costes


def test_producto_sin_coste_queda_pendiente_nunca_cero():
    """La API real no trae coste en /products: None («pendiente»), no 0."""
    p = HProxyClient._parse_product({
        "id": "residential-lite",
        "name": "Residential Lite",
        "unit": "GB",
        "state": "active",
        "available": True,
        "minQuantity": 1,
        "maxQuantity": 500,
    })
    assert p.cost_cents is None
    assert p.list_cents is None
    # El objeto aditivo «price» (spec: «a ladder's rungs in cents»): directo.
    p2 = HProxyClient._parse_product({"id": "x", "unit": "GB", "price": {"yourCostCents": 40, "listCents": 55}})
    assert p2.cost_cents == 40 and p2.list_cents == 55
    # Escalera de peldaños (tier): el primer peldaño con yourCostCents manda.
    p3 = HProxyClient._parse_product({
        "id": "y", "unit": "Mbps",
        "price": {"rungs": [
            {"quantity": 10, "yourCostCents": 800, "listCents": 1200},
            {"quantity": 25, "yourCostCents": 1800, "listCents": 2700},
        ]},
    })
    assert p3.cost_cents == 800 and p3.list_cents == 1200
    # Nulos/inválidos: None, jamás 0.
    p4 = HProxyClient._parse_product({"id": "z", "price": {"yourCostCents": None, "listCents": "n/a"}})
    assert p4.cost_cents is None and p4.list_cents is None


async def test_precio_pendiente_bloquea_venta_y_cotizacion(env):
    """Sin coste verificado no hay comercialización (la puerta de los $0.00)."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        assert product.cost_cents is None  # sincronizado, aún sin verificar
    # list_sellable lo excluye: no aparece como comercializable.
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert await bundle.catalog.get_by_provider_id("residential-lite")
        assert not await bundle.catalog.list_sellable("residential")
        assert await bundle.catalog.enabled_categories() == []
        # Cotizar sobre un coste desconocido: PricingError, no $0.00.
        with pytest.raises(PricingError):
            await bundle.orders.quote_order(product, 5)


async def test_verificar_costes_contra_el_price_door(env):
    """verify_costs: yourCostCents unitario + listCents, con sello horario."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        result = await bundle.catalog.verify_costs(env.hp)
        await session.commit()
        assert result["verified"] >= 5
        assert result["pending"] == 0
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        lite = await bundle.catalog.get_by_provider_id("residential-lite")
        # Tarifa negociada de referencia del socio: $0.40/GB; público $0.55.
        assert lite.cost_cents == 40
        assert lite.list_cents == 55
        assert lite.cost_verified_at is not None
        # Con coste verificado ya es comercializable (tras habilitarlo).
        lite.enabled = True
        assert [p.id for p in await bundle.catalog.list_sellable("residential")] == [lite.id]
        await session.commit()


async def test_price_door_fallido_deja_pendiente_no_cero(env):
    """/price caído → «pendiente de verificar», jamás $0.00."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()
    env.hp.fail_quote_products = {"residential-lite"}
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.verify_costs(env.hp)
        await session.commit()
        assert result["failed"] >= 1
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        lite = await bundle.catalog.get_by_provider_id("residential-lite")
        assert lite.cost_cents is None
        assert not await bundle.catalog.list_sellable("residential")


async def test_unitario_y_total_no_se_confunden(env):
    """quote: unitario ≠ totales; y v1.6.10: coste ≠ importe comercial.

    SIN cabecera de cliente: yourCostCents=200 (40×5, nuestro coste) y
    amountCents=listCents=275 (55×5, precio propio de la orden). CON la
    cabecera del cliente: amountCents=250 (50×5, precio de PANEL — la fuente
    del expected_amount_cents oficial, BUG-01).
    """
    q = await env.hp.quote_price("residential-lite", 5)
    assert q.unit_cents == 40          # unitario (coste)
    assert q.total_cents == 200        # total coste = unitario × cantidad
    assert q.amount_cents == 275       # sin cliente: precio propio de la orden (list×qty)
    assert q.list_cents == 275
    assert q.billing_type == "payg"
    q_cliente = await env.hp.quote_price("residential-lite", 5, reseller_customer_id="tg-550")
    assert q_cliente.order_amount_cents == 250   # importe comercial (panel)
    assert q_cliente.total_cents == 200          # el coste NO cambia
    assert q_cliente.margin_cents == 50
    # La orden guarda AMBOS: precio de venta unitario y coste total.
    user = await make_user(env, 550)
    await seed_catalog(env)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, quote = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await session.commit()
        assert order.cost_quote_cents == 200      # coste TOTAL del proveedor
        assert order.total_cents == 400           # precio de venta (100% recargo)
        assert order.unit_price_cents == 80       # unitario de VENTA
        assert quote.cost_unit_cents == 40


# ============================================================ BUG-02: informe


async def test_informe_de_costos_completo_y_solo_lectura(env):
    """Informe: nombre, id, unidad, coste, precio público, cantidades, estado."""
    await seed_catalog(env)
    async with env.sm() as session:
        catalog = env.container.bundle(session).catalog
        report = await catalog.costs_report(env.hp)
        assert report and all(isinstance(r, CostReportRow) for r in report)
        by_id = {r.provider_product_id: r for r in report}

        lite = by_id["residential-lite"]
        assert lite.name and lite.unit == "GB"
        assert lite.cost_cents == 40
        assert lite.list_cents == 55
        assert lite.min_quantity == 1 and lite.max_quantity == 500
        assert lite.allowed_quantities == []
        assert lite.available is True and lite.state == "active"

        # Producto por dirección: variaciones país/periodo del price-list.
        isp = by_id["isp-dedicated"]
        assert isp.unit == "IP"
        assert isp.variations, "debe traer las líneas del price-list"
        usa30 = next(v for v in isp.variations if v.country == "USA" and v.period_days == 30)
        assert usa30.your_cost_cents == 250 and usa30.list_cents == 350

        # Tier con tamaños de pack oficiales (allowedQuantities).
        unlimited = by_id["isp-unlimited"]
        assert unlimited.allowed_quantities == [10, 25, 50, 100]


async def test_informe_no_inventa_lo_no_verificado(env):
    """Lo no verificado viaja como None con su causa: nada se estima."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()
    env.hp.fail_quote_products = {"residential-lite"}
    async with env.sm() as session:
        catalog = env.container.bundle(session).catalog
        result = await catalog.verify_costs(env.hp)
        await session.commit()
        assert result["failed"] >= 1
    async with env.sm() as session:
        catalog = env.container.bundle(session).catalog
        report = await catalog.costs_report(env.hp)
        lite = next(r for r in report if r.provider_product_id == "residential-lite")
        assert lite.cost_cents is None       # pendiente: NO $0.00, NO estimado
        assert lite.verified_at is None


async def test_informe_de_costos_en_el_panel(env, monkeypatch):
    """v1.8.0: el botón «Informe de costos» salió del panel (una pantalla
    menos). El informe COMPLETO sigue disponible a nivel de servicio
    (catálogo/auditoría) con los mismos datos reales."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")
    assert not admin.has_button("Informe de costos")

    # El informe a nivel de servicio sigue intacto y verificado
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        report = await bundle.catalog.costs_report(env.hp)
    lite = next(r for r in report if r.provider_product_id == "residential-lite")
    assert lite.cost_cents == 40
    assert lite.list_cents == 55
    assert lite.unit == "GB"


async def test_catalogo_admin_muestra_precio_pendiente(env, monkeypatch):
    """Sin verificar: el botón del producto avisa «sin precio» y la ficha
    muestra el costo pendiente — nunca $0.00. Tras verificar (servicio, como
    el scheduler), el precio aparece."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        lite = await bundle.catalog.get_by_provider_id("residential-lite")
        lite.enabled = True   # en venta, pero SIN costo verificado todavía
        await session.commit()
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")
    assert admin.has_button("sin precio")
    assert "$0.00" not in admin.text()
    assert not admin.has_button("Verificar costes")   # v1.8.0: fuera del panel
    # Verificar por SERVICIO (lo hace el arranque/scheduler): el precio
    # real sustituye al pendiente.
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.verify_costs(env.hp)
        assert result["verified"] >= 1
        await session.commit()
    await admin.press("‹ Panel")
    await admin.press("Productos y precios")
    assert admin.has_button("$0.80/GB")
    await admin.press("Residencial Lite")
    assert "Tu costo: $0.40/GB" in admin.text()
    assert "$0.00" not in admin.text()


# ============================================================ BUG-03: retirados


async def test_productos_demo_se_retiran_sin_romper_fk(env):
    """Los productos retirados del listado: retired, fila conservada, sin venta."""
    await seed_catalog(env)
    env.hp.hidden_products.update({"ipv4-per-gb", "ipv6-per-gb", "isp-dedicated", "scraper-api-credits"})
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        demo = await bundle.catalog.get_by_provider_id("ipv4-per-gb")
        assert demo.state == "retired"
        assert demo.available is False
        assert demo.id is not None          # la fila NO se borra (FK intacta)
        # Fuera del catálogo comercial Y del administrativo ordinario.
        assert demo not in await bundle.catalog.list_sellable()
        page, total, _ = await bundle.catalog.admin_catalog_page(0, include_retired=False)
        assert all(p.state != "retired" for p in page)
        # Un pedido histórico puede seguir referenciándolo.
        from app.db.models import Order

        order = Order(
            number="HJ-TEST-FK-1", user_id=1, product_id=demo.id,
            provider_product_id=demo.provider_product_id, quantity=1, unit_label="GB",
            unit_price_cents=60, subtotal_cents=60, total_cents=60,
            cost_quote_cents=30, markup_percent=100, status="completed",
            terms_version="t",
        )
        session.add(order)
        await session.commit()  # la clave foránea sigue válida


async def test_estados_parked_y_retired_distinguidos(env):
    """parked (aparcado) ≠ retired (retirado): el primero se conserva visible."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        parked = await bundle.catalog.get_by_provider_id("ipv6-static")
        retired = await bundle.catalog.get_by_provider_id("ipv4-dedicated-old")
        assert parked.state == "parked" and parked.available is False
        assert retired.state == "retired" and retired.available is False
        # Ninguno se vende; retired se oculta del admin, parked se muestra.
        assert not await bundle.catalog.list_sellable("ipv6")
        page, total, _ = await bundle.catalog.admin_catalog_page(0, include_retired=False)
        states = {p.provider_product_id: p.state for p in page}
        assert states.get("ipv6-static") == "parked"
        assert "ipv4-dedicated-old" not in states


async def test_paginacion_de_catalogo_con_total(env, monkeypatch):
    """El catálogo administra pagina con TOTAL real (antes: primeros 12)."""
    await seed_catalog(env)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.catalog.sync_catalog(env.hp)   # refresco sin tocar enable
        await session.commit()
    async with env.sm() as session:
        catalog = env.container.bundle(session).catalog
        _, total, total_pages = await catalog.admin_catalog_page(0, include_retired=True)
        assert total == 11                      # los 11 del mock, NADIE oculto
        assert total_pages == -(-total // CATALOG_PAGE_SIZE)

    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")
    assert "10 productos" in admin.text()            # retirado oculto
    assert admin.has_button("pág 1/2")
    await admin.press("Siguiente ›")
    assert admin.has_button("pág 2/2")
    # v1.8.0: el toggle «Ver retirados» salió del panel (los retirados son
    # historial y solo se ven por servicio).
    assert not admin.has_button("Ver retirados")
    async with env.sm() as session:
        catalog = env.container.bundle(session).catalog
        page0, total, _ = await catalog.admin_catalog_page(0, include_retired=True)
        page1, _, _ = await catalog.admin_catalog_page(1, include_retired=True)
        assert total == 11
        assert any(p.state == "retired" for p in page0 + page1)


async def test_cantidades_permitidas_de_tier(env):
    """allowedQuantities (spec): solo se vende en esos tamaños de pack."""
    await seed_catalog(env)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("isp-unlimited")
        product.enabled = True
        await session.commit()
        user = await make_user(env, 551)
        with pytest.raises(QuantityError):
            await bundle.orders.create_order(user, product, 15, terms_version="t")  # 15 no es tier
        order, _ = await bundle.orders.create_order(user, product, 25, terms_version="t")
        await session.commit()
        assert order.quantity == 25


# ============================================================ BUG-04: monedas


async def test_monedas_formas_reales_de_respuesta():
    """Las formas oficiales/observadas de la API: ninguna se pierde."""
    extract = NowPaymentsClient._extract_currency_list
    # Forma oficial (verificada en vivo contra GET /v1/currencies sin clave).
    assert extract({"currencies": ["btc", "usdtbsc", "usdtton"]}, source="t") == ["btc", "usdtbsc", "usdtton"]
    # Array plano (el envoltorio anterior lo mataba silenciosamente).
    assert extract(["btc", "eth"], source="t") == ["btc", "eth"]
    # Objetos por elemento.
    assert extract({"currencies": [{"currency": "btc"}, {"code": "eth"}]}, source="t") == ["btc", "eth"]
    # Lista realmente vacía: vacío real, sin error.
    assert extract({"currencies": []}, source="t") == []
    assert extract([], source="t") == []
    # Formas NO reconocidas: NpError — jamás «vacío» silencioso.
    for unexpected in ({"unknown": 1}, "btc", 42, None, {"currencies": {"btc": 1}}):
        with pytest.raises(NpError):
            extract(unexpected, source="t")


async def test_diagnostico_de_monedas_distingue_causas(env):
    """Vacío real ≠ error HTTP ≠ red caída: conclusiones distintas."""

    async def diag() -> dict:
        # Cada diagnóstico con su propia sesión gestionada (sin fugas).
        async with env.sm() as session:
            return await env.container.bundle(session).payments.diagnose_coins()

    # 1) Todo bien.
    d = await diag()
    assert d["conclusion"] == "ok"
    assert d["merchant"]["count"] == 8
    assert d["public"]["status"] == "ok" and d["public"]["count"] >= 20
    assert d["merchant"]["sample"][0] == "btc"

    # 2) Comercio SIN monedas (vacío real): instrucciones Coin settings.
    env.np.merchant_coins_mode = "empty"
    d = await diag()
    assert d["conclusion"] == "empty_merchant_coins"
    assert d["merchant"]["count"] == 0
    assert d["public"]["status"] == "ok"      # la API vive: no es un fallo
    assert "Coin settings" in d["hint"]

    # 3) Error HTTP del comercio con API viva.
    env.np.merchant_coins_mode = "error"
    d = await diag()
    assert d["conclusion"] == "merchant_coins_error"
    assert d["merchant"]["error"] == "HTTP 500"
    assert d["public"]["status"] == "ok"

    # 4) Red caída: nada responde.
    env.np.fail_currencies = True
    d = await diag()
    assert d["conclusion"] == "api_unreachable"
    env.np.merchant_coins_mode = "dict"
    env.np.fail_currencies = False


async def test_sin_monedas_la_compra_llega_a_la_factura(env, monkeypatch):
    """v1.6.0: sin monedas configuradas (ni propias ni del comercio) y sin
    dominio, la compra NO se atasca: la factura alojada se genera igualmente
    y la criptomoneda se elige en la página de NOWPayments (el callejón de
    BUG-04 es estructuralmente imposible: ya no hay selector interno)."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    env.np.merchant_coins_mode = "empty"   # comercio sin monedas habilitadas

    client = await make_client(env, monkeypatch, 777)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")
    text = client.text()
    # Factura alojada directa: enlace individual y sin direcciones internas.
    assert "Factura de pago" in text
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]
    assert "Dirección de pago" not in text
    async with env.sm() as session:
        from app.db.models import Order as OrderRow, Payment

        assert (await session.execute(select(OrderRow))).scalars().first() is not None
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.invoice_id and payment.invoice_url
    env.np.merchant_coins_mode = "dict"


async def test_monedas_vacias_via_script(monkeypatch, capsys):
    """v1.6.5: el diagnóstico de monedas salió del panel y vive en
    scripts/costs_report.py --coins: un vacío REAL (0 monedas) sigue
    distinguiéndose con la instrucción concreta (Coin settings)."""
    import importlib.util
    from types import SimpleNamespace

    from app import config as config_mod
    from app.integrations import nowpayments as np_pkg
    from app.integrations.nowpayments import MockNowPaymentsClient

    spec = importlib.util.spec_from_file_location(
        "costs_report_script_v140", str(__import__("pathlib").Path(__file__).resolve().parents[2] / "scripts" / "costs_report.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    fake_settings = SimpleNamespace(
        hproxy_api_key="hpx_no_se_imprime",
        hproxy_api_base_url="https://hproxy.com/api/v1",
        nowpayments_api_key="np_no_se_imprime",
        nowpayments_base_url="https://api.nowpayments.io/v1",
        nowpayments_sandbox=False,
    )
    mock = MockNowPaymentsClient()
    mock.merchant_coins_mode = "empty"   # vacío real: instrucción Coin settings
    monkeypatch.setattr(config_mod, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(np_pkg, "NowPaymentsClient", lambda _k, _u, **_kw: mock)

    rc = await mod.coins_report(as_json=False)
    out = capsys.readouterr().out
    assert rc == 0
    assert "Monedas del comercio (GET /merchant/coins): ok · 0" in out
    assert "tu comercio no tiene monedas" in out
    assert "Coin settings" in out
    assert "np_no_se_imprime" not in out


# ============================================================ BUG-05: mínimos/precisión


async def test_importe_pequeno_sigue_recibiendo_factura(env):
    """v1.6.0: el mínimo por criptomoneda lo aplica la PÁGINA de NOWPayments,
    no el bot: un pedido de $0.80 obtiene su factura alojada igualmente
    (antes se rechazaba por el mínimo consultado en Telegram)."""
    await seed_catalog(env)
    user = await make_user(env, 552)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        await session.commit()
        order_id = order.id

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await bundle.orders.get_for_user(user.id, order_id)
        payment = await bundle.payments.create_invoice_for_order(order)
        assert payment.invoice_id
        assert payment.invoice_url
        assert payment.pay_currency is None  # moneda: en la página


async def test_factura_en_importe_exacto(env):
    """v1.6.0: cualquier importe ($5.00 con el mock en min_amount=5.0) obtiene
    factura alojada: sin mínimo interno, la página de NOWPayments gestiona el
    mínimo de cada criptomoneda elegida."""
    await seed_catalog(env)
    env.np.min_amount = 5.0
    user = await make_user(env, 553)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("isp-dedicated")
        product.enabled = True
        await session.commit()
        order, _ = await bundle.orders.create_order(
            user, product, 1, country="USA", period_days=30, terms_version="t"
        )
        await session.commit()
        assert order.total_cents == 500
        payment = await bundle.payments.create_invoice_for_order(order)
        assert payment.invoice_id and payment.invoice_url


async def test_importe_de_factura_con_precision_exacta(env):
    """12345 céntimos → 123.45 USD exacto (Decimal, sin ruido binario)."""
    assert float((decimal_to_cents("123.45")) == 12345)
    await seed_catalog(env)
    user = await make_user(env, 554)
    seen: dict = {}

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        # Importe «incómodo» con céntimos no redondos.
        order.total_cents = 12345
        await session.commit()
        order_id = order.id

    original = env.np.create_invoice

    async def spy(**kwargs):
        seen.update(kwargs)
        return await original(**kwargs)

    env.np.create_invoice = spy
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await bundle.orders.get_for_user(user.id, order_id)
        await bundle.payments.create_invoice_for_order(order)
    assert seen["price_amount"] == 123.45
    assert seen["price_currency"] == "usd"
    # v1.6.0: sin pay_currency — la moneda se elige en la página.
    assert "pay_currency" not in seen or seen.get("pay_currency") is None


def test_etiqueta_de_moneda_y_red_sin_ambiguedad():
    """Identificador oficial → etiqueta con red (usdtbsc ≠ usdterc20)."""
    assert currency_label("usdtbsc") == "USDT (BSC (BEP20))"
    assert currency_label("usdterc20") == "USDT (Ethereum (ERC20))"
    assert currency_label("usdtton") == "USDT (TON)"
    assert currency_label("btc") == "BTC"
    assert currency_label("usdtbsc") != currency_label("usdterc20")


async def test_sin_teclado_de_moneda_en_telegram(env, monkeypatch):
    """v1.6.0: SIN selector de criptomonedas dentro de Telegram: tras aceptar
    la cotización aparece directamente la factura alojada y ningún botón de
    moneda o red (las etiquetas moneda+red de BUG-05 ya no existen aquí)."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    client = await make_client(env, monkeypatch, 778)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")
    labels = [b.get("text") or "" for b in client.buttons()]
    assert "Factura de pago" in client.text()
    assert not any("USDT" in t or "BEP20" in t or t == "ETH" for t in labels), labels
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]


async def test_cancelar_obsoletos_solo_toca_awaiting_payment(env):
    """Limpieza auditada: solo awaiting_payment; nada pagado se toca."""
    await seed_catalog(env)
    user = await make_user(env, 555)
    invoice_id, _ = await __import__("tests.conftest", fromlist=["make_paid_order"]).make_paid_order(
        env, user, quantity=5, enable_live=True
    )
    # Pedido antiguo pendiente de pago (residual de pruebas).
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        old, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        old.created_at -= timedelta(hours=30)
        await session.commit()
        old_id = old.id

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        numbers = await bundle.orders.cancel_obsolete(older_than_hours=24, actor_id=ADMIN_TG)
        await session.commit()
        assert len(numbers) == 1
        # Auditoría conservada: cancelación + limpieza registradas.
        actions = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "order.cancelled" in actions and "order.obsolete_cleanup" in actions

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        cancelled = await session.get(__import__("app.db.models", fromlist=["Order"]).Order, old_id)
        assert cancelled.status == "cancelled"
        # El pedido PAGADO no se marcó pagado sin evidencia ni se canceló.
        paid = (
            await session.execute(
                select(__import__("app.db.models", fromlist=["Order"]).Order)
                .where(__import__("app.db.models", fromlist=["Order"]).Order.status == "completed")
            )
        ).scalars().first()
        assert paid is not None
        assert paid.status == "completed"


# ============================================================ consistencia de saldo


async def test_un_saldo_no_se_compromete_dos_veces(env):
    """$3 de saldo no respalda dos pedidos de $2 simultáneos (reserva)."""
    await seed_catalog(env)
    user_a = await make_user(env, 556)
    user_b = await make_user(env, 557)

    env.hp.balance_cents = 300  # $3.00
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        # A crea un pedido abierto de coste $2 (awaiting_payment, sin pagar).
        order_a, _ = await bundle.orders.create_order(user_a, product, 5, terms_version="t")
        await session.commit()
        order_a_id = order_a.id
        # B intenta otro pedido de coste $2: 300 − 200 reservados = 100 < 200.
        order_b, _ = await bundle.orders.create_order(user_b, product, 5, terms_version="t")
        await session.commit()
        order_b_id = order_b.id

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order_b = await bundle.orders.get_for_user(user_b.id, order_b_id)
        with pytest.raises(ProviderBalanceError):
            await bundle.payments.create_invoice_for_order(order_b)
        # La auditoría del bloqueo queda registrada con el saldo RESERVADO
        # (en el flujo real la persistencia llega con el commit del handler).
        await session.flush()
        blocked = [
            a for a in (await session.execute(select(AuditLog))).scalars()
            if a.action == "payment.blocked_provider_balance"
        ]
        assert blocked and blocked[0].data["reserved_cents"] == 200
        await session.rollback()

    # Cancelado el pedido de A, la reserva se libera y B sí puede facturar.
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order_a = await bundle.orders.get_for_user(user_a.id, order_a_id)
        assert await bundle.orders.cancel_pending(order_a, "prueba: liberar reserva")
        await session.commit()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order_b = await bundle.orders.get_for_user(user_b.id, order_b_id)
        payment = await bundle.payments.create_invoice_for_order(order_b)
        await session.commit()
        assert payment.invoice_id


# ============================================================ aislamiento BotUlp


async def test_cliente_np_solo_usa_endpoints_de_lectura_y_factura():
    """La cuenta NOWPayments (compartida con BotUlp) no se modifica.

    Se inspecciona el cliente REAL: cada llamada _request debe ser un GET de
    lectura o la creación de factura/pago. Cualquier endpoint que cambie
    ajustes de la cuenta (payouts, settings, balances…) queda prohibido.
    """
    import inspect
    import re

    src = inspect.getsource(NowPaymentsClient)
    calls = re.findall(r'self\._request\(\s*"(\w+)"\s*,\s*"([^"]+)"', src)
    assert calls, "no se encontraron llamadas a _request en el cliente"
    allowed = {
        ("GET", "/currencies"),
        ("GET", "/merchant/coins"),
        ("GET", "/min-amount"),
        ("POST", "/invoice"),
        ("POST", "/payment"),
        # v1.6.8 (modelo BotUlp): SOLO endpoints con x-api-key. El listado
        # GET /payment/ (exige JWT del panel), POST /auth y POST
        # /invoice-payment (exige fijar moneda) FUERON ELIMINADOS del cliente:
        # ni el código ni las credenciales existen.
    }
    for method, path in calls:
        assert (method, path) in allowed, f"endpoint no autorizado: {method} {path}"
    # Ningún método del cliente muta la cuenta: ni payouts ni settings.
    forbidden = ("payout", "settings", "account", "balance", "withdraw", "delete", "patch")
    for method_name in dir(NowPaymentsClient):
        if method_name.startswith("_"):
            continue
        attr = getattr(NowPaymentsClient, method_name)
        if not callable(attr):
            continue  # constantes de clase (p. ej. CURRENCY_LIST_KEYS)
        body = inspect.getsource(attr).lower()
        for word in forbidden:
            assert f'"/{word}' not in body, f"{method_name} toca /{word} (prohibido)"


async def test_script_de_informe_de_costos(monkeypatch, capsys):
    """scripts/costs_report.py: informe local completo, solo lectura.

    Se inyectan los clientes SIMULADOS (sin red): el script debe producir la
    tabla (coste verificado, pendiente, variaciones) sin imprimir ninguna
    clave. Contra la API real lo ejecuta el titular en su VPS.
    """
    import importlib.util
    from types import SimpleNamespace

    from app import config as config_mod
    from app.integrations import hproxy as hproxy_pkg
    from app.integrations.hproxy import MockHProxyClient

    spec = importlib.util.spec_from_file_location(
        "costs_report_script", str(__import__("pathlib").Path(__file__).resolve().parents[2] / "scripts" / "costs_report.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    fake_settings = SimpleNamespace(
        hproxy_api_key="hpx_clave_real_no_se_imprime",
        hproxy_api_base_url="https://hproxy.com/api/v1",
        nowpayments_api_key="np_clave_real_no_se_imprime",
        nowpayments_base_url="https://api.nowpayments.io/v1",
        nowpayments_sandbox=False,
    )
    monkeypatch.setattr(config_mod, "get_settings", lambda: fake_settings)
    mock_client = MockHProxyClient()
    mock_client.fail_quote_products = {"residential-lite"}  # price door caído
    monkeypatch.setattr(
        hproxy_pkg, "HProxyClient",
        lambda _key, _base_url, **_kw: mock_client,
    )

    # La corrutina directamente (main() usa asyncio.run, válido fuera de bucle).
    rc = await mod.costs_report(as_json=False)
    out = capsys.readouterr().out
    assert rc == 0
    assert "INFORME DE COSTOS COMERCIALES" in out
    assert "$0.40/GB" not in out                   # Lite sin price door: nada
    assert "$1.10/GB" in out                       # Premium: coste verificado
    assert "PENDIENTE DE VERIFICAR" in out         # sin price door no inventa
    assert "Error de verificación" in out
    assert "Variaciones USA" in out                 # price-list por dirección
    assert "Total productos remotos: 11" in out
    assert "con error de verificación: 1" in out
    assert "solo lectura" in out
    # Ningún secreto en la salida.
    assert "hpx_clave_real_no_se_imprime" not in out
