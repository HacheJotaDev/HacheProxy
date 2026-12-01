"""Regresiones v1.4.1 — corrección del parser de NOWPayments.

Basadas en la respuesta REAL autenticada de GET /merchant/coins (producción
del socio):

    {"selectedCurrencies": ["TRVL", "USDCARC20", "CHIPARB", "USDTOPBNB",
     "GBSC", "KTABASE", "ASTERBSC", "OKB", "USDTARC20"]}

- El parser reconoce «selectedCurrencies» (antes: «objeto sin lista de
  monedas reconocible» → el comercio quedaba sin monedas).
- Normalización de caja SIN perder la red del sufijo: la lista pública real
  está 100% en minúsculas (verificado en vivo: usdcarc20, usdtarc20, chiparb,
  asterbsc, okb) — mayúsculas y minúsculas producen el mismo identificador
  y la misma etiqueta con red.
- Errores DISTINTOS: interpretación (NpParseError, la API respondió pero la
  forma no se entiende) ≠ autenticación (NpError HTTP 401/403) ≠ red caída ≠
  lista realmente vacía. El diagnóstico NUNCA informa «0 monedas» ante un
  error de lectura (las monedas son ilegibles, no inexistentes).
- El producto pendiente de verificar: causa persistida POR PRODUCTO y
  reintentos oficiales (price door por país/periodo + /options).

Sin pagos, pedidos ni cambios en configuraciones compartidas: todo contra
los simuladores (controles de abuso y gate de aprovisionamiento intactos).
"""

from __future__ import annotations

import pytest

from app.integrations.hproxy import HProxyError
from app.integrations.nowpayments.client import NowPaymentsClient
from app.integrations.nowpayments.mock import MOCK_SELECTED_CURRENCIES
from app.integrations.nowpayments.schemas import NpError, NpParseError
from app.money import currency_label
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client

# Respuesta REAL autenticada de GET /merchant/coins (producción del socio).
REAL_MERCHANT_COINS_RESPONSE = {
    "selectedCurrencies": [
        "TRVL",
        "USDCARC20",
        "CHIPARB",
        "USDTOPBNB",
        "GBSC",
        "KTABASE",
        "ASTERBSC",
        "OKB",
        "USDTARC20",
    ]
}

# La misma lista, normalizada a la convención canónica (minúsculas) de la
# API — verificada en vivo contra GET /v1/currencies (lista 100% minúsculas).
REAL_MERCHANT_COINS_NORMALIZED = [
    "trvl",
    "usdcarc20",
    "chiparb",
    "usdtopbnb",
    "gbsc",
    "ktabase",
    "asterbsc",
    "okb",
    "usdtarc20",
]


# ================================================== selectedCurrencies (parser)


async def test_parser_reconoce_la_respuesta_real_del_comercio():
    """El JSON REAL autenticado se interpreta íntegro (la causa del error)."""
    got = NowPaymentsClient._extract_currency_list(
        REAL_MERCHANT_COINS_RESPONSE, source="/merchant/coins"
    )
    assert got == REAL_MERCHANT_COINS_NORMALIZED
    assert len(got) == 9


async def test_normalizacion_de_caja_sin_perder_la_red():
    """Mayúsculas del comercio y minúsculas canónicas: mismo identificador.

    La red viaja en el sufijo y sobrevive a la normalización: ARC20, opBNB,
    BSC, Base y Arbitrum siguen identificándose en la etiqueta.
    """
    extract = NowPaymentsClient._extract_currency_list
    for upper, lower in zip(MOCK_SELECTED_CURRENCIES, REAL_MERCHANT_COINS_NORMALIZED):
        assert extract({"selectedCurrencies": [upper]}, source="t") == [lower]
        assert extract({"currencies": [lower]}, source="t") == [lower]
    # Etiquetas con red identificada, idénticas con cualquier caja:
    assert currency_label("USDCARC20") == currency_label("usdcarc20") == "USDC (ARC20)"
    assert currency_label("USDTARC20") == currency_label("usdtarc20") == "USDT (ARC20)"
    assert currency_label("USDTOPBNB") == currency_label("usdtopbnb") == "USDT (opBNB)"
    assert currency_label("KTABASE") == "KTA (Base)"
    assert currency_label("CHIPARB") == "CHIP (Arbitrum)"
    assert currency_label("ASTERBSC") == "ASTER (BSC (BEP20))"
    assert currency_label("GBSC") == "G (BSC (BEP20))"
    # Tokens nativos sin sufijo de red: sin paréntesis inventado.
    assert currency_label("TRVL") == "TRVL"
    assert currency_label("OKB") == "OKB"


async def test_formas_reconocidas_y_preferencia_oficial():
    """«currencies» (forma pública) sigue funcionando y tiene preferencia."""
    extract = NowPaymentsClient._extract_currency_list
    assert extract({"currencies": ["btc"]}, source="t") == ["btc"]
    assert extract({"coins": ["btc"]}, source="t") == ["btc"]
    assert extract(["btc"], source="t") == ["btc"]
    assert extract({"currencies": [{"currency": "btc"}, {"code": "eth"}]}, source="t") == ["btc", "eth"]
    assert extract({"selectedCurrencies": ["BTC"]}, source="t") == ["btc"]
    # Con varias claves presentes, la forma pública oficial manda.
    both = {"currencies": ["btc"], "selectedCurrencies": ["eth"], "coins": ["ltc"]}
    assert extract(both, source="t") == ["btc"]


async def test_objetos_y_espacios_en_selected_currencies():
    """Elementos objeto y con espacios: se normalizan igual de bien."""
    extract = NowPaymentsClient._extract_currency_list
    assert extract({"selectedCurrencies": [{"currency": " TRVL "}, {"code": "OKB"}]}, source="t") == [
        "trvl",
        "okb",
    ]


# ============================================ distinción de causas de fallo


async def test_error_de_interpretacion_cita_las_claves_recibidas():
    """NpParseError distinto de NpError HTTP: forma desconocida diagnosticada."""
    with pytest.raises(NpParseError) as exc:
        NowPaymentsClient._extract_currency_list({"loquesea": [1]}, source="/merchant/coins")
    assert "Claves recibidas: [loquesea]" in str(exc.value)
    assert "selectedCurrencies" in str(exc.value)
    assert exc.value.status_code is None
    # NpParseError ES NpError (compatibilidad de los que ya lo capturan),
    # pero los errores de autenticación siguen siendo otro tipo de fallo.
    assert issubclass(NpParseError, NpError)


async def test_diagnostico_distingue_cinco_causas(env):
    """ok ≠ vacío real ≠ interpretación ≠ HTTP (auth) ≠ red caída."""

    async def diag() -> dict:
        async with env.sm() as session:
            return await env.container.bundle(session).payments.diagnose_coins()

    # 1) La respuesta REAL del comercio: legible y con sus 9 monedas.
    env.np.merchant_coins_mode = "selected"
    d = await diag()
    assert d["conclusion"] == "ok"
    assert d["merchant"]["count"] == 9
    assert d["merchant"]["sample"] == REAL_MERCHANT_COINS_NORMALIZED[:8]
    assert d["merchant"]["shape"] == "selectedCurrencies"

    # 2) Vacío REAL (lista reconocida sin monedas): instrucción Coin settings.
    env.np.merchant_coins_mode = "empty"
    d = await diag()
    assert d["conclusion"] == "empty_merchant_coins"
    assert d["merchant"]["count"] == 0
    assert d["public"]["status"] == "ok"
    assert "Coin settings" in d["hint"]

    # 3) Error de INTERPRETACIÓN: la API respondió, la forma no se entendió.
    env.np.merchant_coins_mode = "unknown"
    d = await diag()
    assert d["conclusion"] == "merchant_coins_parse_error"
    # count None: NO se afirma «0 monedas» — son ilegibles, no inexistentes.
    assert d["merchant"]["count"] is None
    assert d["public"]["status"] == "ok"          # la API está viva
    assert "no se pudo interpretar" in d["hint"]
    assert "0 monedas" not in d["hint"].replace("NO se afirma que el comercio tenga 0 monedas", "")

    # 4) Error HTTP (autenticación/entorno): 401/403, con estado exacto.
    env.np.merchant_coins_mode = "error"
    d = await diag()
    assert d["conclusion"] == "merchant_coins_error"
    assert d["merchant"]["error"] == "HTTP 500"
    assert d["merchant"]["count"] is None

    # 5) Red caída: nada responde.
    env.np.fail_currencies = True
    d = await diag()
    assert d["conclusion"] == "api_unreachable"
    env.np.merchant_coins_mode = "dict"
    env.np.fail_currencies = False


async def test_diagnostico_de_monedas_no_informa_cero_ante_error(env, monkeypatch):
    """v1.6.5: el diagnóstico salió del panel (vive en
    scripts/costs_report.py --coins): el SERVICIO nunca concluye «0 monedas»
    si la respuesta no se pudo interpretar (regresión del caso real
    selectedCurrencies)."""
    await seed_catalog(env)
    env.np.merchant_coins_mode = "unknown"
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        diag = await bundle.payments.diagnose_coins()
    assert diag["merchant"]["status"] == "parse_error"
    assert diag["conclusion"] == "merchant_coins_parse_error"
    # Ante error de lectura NO hay recuento (None): jamás se informa «0».
    assert diag["merchant"]["count"] is None

    # Con la respuesta REAL del comercio: las 9 monedas, legibles.
    env.np.merchant_coins_mode = "selected"
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        diag = await bundle.payments.diagnose_coins()
    assert diag["conclusion"] == "ok"
    assert diag["merchant"]["count"] == 9
    assert "trvl" in diag["merchant"]["sample"]
    env.np.merchant_coins_mode = "dict"


async def test_error_de_lectura_de_monedas_no_bloquea_la_compra(env, monkeypatch):
    """v1.6.0: una respuesta ilegible de /merchant/coins ya NO puede dejar la
    compra en callejón: la factura alojada se genera sin depender de ninguna
    lista de monedas (la moneda se elige en la página de NOWPayments). El
    diagnóstico de monedas sigue disponible en scripts/costs_report.py
    --coins."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    env.np.merchant_coins_mode = "unknown"
    client = await make_client(env, monkeypatch, 777)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")
    # Factura alojada directa: sin callejón ni dependencia de listas de monedas
    assert "Factura de pago" in client.text()
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]
    env.np.merchant_coins_mode = "dict"


async def test_lista_real_del_comercio_no_aparece_en_telegram(env, monkeypatch):
    """v1.6.0: las monedas reales del comercio (forma «selected» de
    /merchant/coins) ya no se muestran como botones en Telegram: la
    criptomoneda se elige en la página de la factura alojada y ninguna
    pantalla del bot depende de la lista (v1.4.1 las mostraba)."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    env.np.merchant_coins_mode = "selected"
    client = await make_client(env, monkeypatch, 779)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    for _ in range(4):  # 5 GB
        await client.press("+")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")
    # Factura alojada inmediata: ninguna de las 9 monedas reales aparece
    # como botón de Telegram (ni monedas ni redes).
    assert "Factura de pago" in client.text()
    labels = [b.get("text") or "" for b in client.buttons()]
    assert not any("USDC" in t or "USDT" in t or t == "OKB" for t in labels), labels
    # La lista real del comercio sigue legible para diagnóstico (solo lectura):
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        merchant = await bundle.payments.merchant_currencies_safe()
        assert "usdcarc20" in merchant and "usdtopbnb" in merchant and "okb" in merchant
    env.np.merchant_coins_mode = "dict"


async def test_producto_pendiente_nombra_causa_y_reintenta_pais(env):
    """El informe nombra el producto pendiente y su causa exacta (v1.4.1)."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()

    # residential-lite: price door caído del todo → causa persistida.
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
        assert "price door no disponible" in (lite.meta or {}).get("cost_verification_error", "")
        assert not await bundle.catalog.list_sellable("residential")

        # El INFORME nombra producto y causa (no solo «pendiente»).
        report = await bundle.catalog.costs_report(env.hp)
        row = next(r for r in report if r.provider_product_id == "residential-lite")
        assert row.cost_cents is None
        assert row.error and "price door no disponible" in row.error
        await session.rollback()

    # Al recuperarse el price door, la causa se limpia y el coste se fija.
    env.hp.fail_quote_products = set()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.verify_costs(env.hp)
        await session.commit()
        assert result["verified"] >= 5
        lite = await bundle.catalog.get_by_provider_id("residential-lite")
        assert lite.cost_cents == 40
        assert "cost_verification_error" not in (lite.meta or {})


async def test_reintento_con_pais_cuando_la_forma_miente(env):
    """Producto por-unidad que exige país: la verificación lo descubre."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()

    # ipv4-per-gb clasificado por-unidad, pero /price exige país (real: un
    # producto por dirección mal clasificado por la heurística de forma).
    env.hp.require_country_products = {"ipv4-per-gb"}
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.verify_costs(env.hp)
        await session.commit()
        # El reintento con USA/30 encontró el coste: verificado igualmente.
        row = await bundle.catalog.get_by_provider_id("ipv4-per-gb")
        assert row.cost_cents == 30
        assert row.cost_verified_at is not None
        assert result["failed"] == 0
    env.hp.require_country_products = set()


async def test_reintento_con_options_cuando_usa_no_esta_a_la_venta(env):
    """Producto por-IP sin USA a la venta: /options da el primer país."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()

    # isp-dedicated SIN USA a la venta (error real de país no disponible):
    # intento 1 (USA) falla; /options devuelve [DEU, USA] → cotiza DEU/30.
    env.hp.fail_quote_countries = {"isp-dedicated": {"USA"}}
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.verify_costs(env.hp)
        await session.commit()
        assert result["failed"] == 0
        row = await bundle.catalog.get_by_provider_id("isp-dedicated")
        # Cotización DEU/30 del price door del mock: your 270 por IP.
        assert row.cost_cents == 270
        assert row.cost_verified_at is not None
        assert "cost_verification_error" not in (row.meta or {})
    env.hp.fail_quote_countries = {}


async def test_producto_irrecuperable_permanece_pendiente_con_causa(env, monkeypatch):
    """Ni price door ni /options: pendiente, sin venta, con la causa en el panel."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        lite = await bundle.catalog.get_by_provider_id("residential-lite")
        lite.enabled = True   # el resto del test: lite en venta pero sin costo
        await session.commit()

    env.hp.fail_quote_products = {"residential-lite"}

    class NoOptions:
        """/options también caído: sin salida alguna (solo lectura)."""

        async def product_options(self, product_id):
            raise HProxyError("500 (mock): options no disponible", status_code=500, code="internal_error")

    real_quote = env.hp.quote_price
    real_options = env.hp.product_options

    async def quote_with_dead_options(pid, qty, **kw):
        if pid == "residential-lite":
            raise HProxyError("503 (mock): price door caído", status_code=503, code="unavailable")
        return await real_quote(pid, qty, **kw)

    env.hp.quote_price = quote_with_dead_options
    env.hp.product_options = NoOptions().product_options
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.verify_costs(env.hp)
        await session.commit()
        assert result["failed"] >= 1
        lite = await bundle.catalog.get_by_provider_id("residential-lite")
        assert lite.cost_cents is None
        assert "price door caído" in (lite.meta or {}).get("cost_verification_error", "")
        assert not await bundle.catalog.list_sellable("residential")
        await session.rollback()
    env.hp.quote_price = real_quote
    env.hp.product_options = real_options
    env.hp.fail_quote_products = set()

    # v1.8.0: el panel muestra el producto SIN precio (sin costo no hay
    # venta) y la ficha conserva la causa persistida; el informe de costos
    # con la causa vive a nivel de servicio.
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")
    assert not admin.has_button("Informe de costos")
    assert admin.has_button("sin precio")
    await admin.press("Residencial Lite")
    assert "Tu costo: pendiente de verificar" in admin.text()
    assert "$0.00" not in admin.text()
    # La causa exacta sigue en la base (persistida, no re-verificada)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        lite = await bundle.catalog.get_by_provider_id("residential-lite")
        assert "price door caído" in (lite.meta or {}).get("cost_verification_error", "")
    env.hp.quote_price = real_quote
    env.hp.product_options = real_options


# ============================================ informe de costos completo


async def test_informe_de_costos_completo_funciona(env, monkeypatch):
    """v1.8.0: el informe de costos salió del panel; el SERVICIO sigue
    entregando el informe completo: verificados + pendientes con causa y
    estado real — sin inventar ningún $0.00."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")
    assert not admin.has_button("Informe de costos")

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        report = await bundle.catalog.costs_report(env.hp)
    # Los 11 productos del mock, verificados o pendientes con causa.
    assert len(report) == 11
    lite = next(r for r in report if r.provider_product_id == "residential-lite")
    assert lite.cost_cents == 40
    assert lite.list_cents == 55
    assert lite.unit == "GB"
    assert lite.min_quantity >= 1
    # Variaciones país/periodo del price-list oficial en algún producto.
    assert sum(len(r.variations) for r in report) >= 1
    assert any(v.country for r in report for v in r.variations)
    # El parque retirado/aparcado aparece con su estado real.
    assert any(r.state in ("retired", "parked") or not r.available for r in report)
    assert all(r.cost_cents != 0 for r in report)


async def test_script_de_monedas_con_respuesta_real(monkeypatch, capsys):
    """scripts/costs_report.py --coins: legible con la lista real y sus redes."""
    import importlib.util
    from types import SimpleNamespace

    from app import config as config_mod
    from app.integrations import nowpayments as np_pkg
    from app.integrations.nowpayments import MockNowPaymentsClient

    spec = importlib.util.spec_from_file_location(
        "costs_report_script_141", str(__import__("pathlib").Path(__file__).resolve().parents[2] / "scripts" / "costs_report.py")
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
    mock.merchant_coins_mode = "selected"
    monkeypatch.setattr(config_mod, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(np_pkg, "NowPaymentsClient", lambda _k, _u, **_kw: mock)

    rc = await mod.coins_report(as_json=False)
    out = capsys.readouterr().out
    assert rc == 0
    assert "Monedas del comercio (GET /merchant/coins): ok · 9" in out
    assert "trvl, usdcarc20, chiparb" in out
    assert "Monedas generales (GET /currencies, público): ok · 20" in out
    assert "CONCLUSIÓN: el comercio tiene monedas habilitadas" in out
    assert "np_no_se_imprime" not in out
    assert "hpx_no_se_imprime" not in out
