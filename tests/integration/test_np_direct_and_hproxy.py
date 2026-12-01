"""Regresiones v1.2.0: pago directo sin dominio, puertas comerciales y
catálogo demo/comercial.

Contexto (verificado contra las APIs reales, solo lectura):
- GET /v1/invoice/{id} NO existe: el estado de una factura alojada solo se
  conoce por IPN (payment_id) o por GET /payment/{payment_id}.
- Sin PUBLIC_BASE_URL no hay IPN → el bot emite PAGOS DIRECTOS (POST
  /v1/payment) que devuelven payment_id + pay_address: conciliables por
  consulta, sin webhooks ni dominio.
- La spec oficial de HProxy (hproxy.com/api/v1/openapi.json) define botShelf
  (productos fuera del estante del bot), price_changed (409, nada cobrado),
  already_applied (409 de crédito = éxito idempotente) y get_me (sondeo
  canónico de clave, con scopes).
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.db.models import Order, Payment, Product
from app.integrations.hproxy.mock import MockHProxyClient
from app.integrations.hproxy.schemas import HProxyError
from app.services.payments import CurrencyRequiredError
from app.services.orders import OrderError
from tests.conftest import make_user, seed_catalog
from tests.integration.tg_client import make_client


async def _walk_to_currency_screen(client):
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    for _ in range(4):  # 5 GB: supera el importe mínimo ($2.00) del mock
        await client.press("+")
    await client.press("Cotizar")
    await client.press("Acepto")  # términos → pantalla de moneda


async def _enable_currencies(env, currencies=("btc", "eth")):
    from app.services.settings_service import SettingsService

    async with env.sm() as session:
        await SettingsService(session, env.settings).set(
            "nowpayments_enabled_currencies", list(currencies)
        )
        await session.commit()


async def test_pago_directo_sin_dominio_flujo_completo(env, monkeypatch):
    """Sin PUBLIC_BASE_URL: sin «auto», pago directo con dirección, verificable."""
    await seed_catalog(env)
    await _enable_currencies(env)
    env.settings.public_base_url = ""  # sin dominio público: sin IPN

    client = await make_client(env, monkeypatch, 600)
    await client.start()
    await _walk_to_currency_screen(client)
    assert "Elige la criptomoneda de pago" in client.text()
    # Sin dominio NO se ofrece «Elegir moneda al pagar» (auto): el pago
    # directo exige moneda explícita.
    assert "Elegir moneda al pagar" not in client.raw_text()
    assert "Se generará tu factura" in client.text()

    await client.press("BTC")
    assert "Factura de pago" in client.text()
    assert "Dirección de pago" in client.text()
    assert "Dirección de pago" in client.text()
    assert "Envía exactamente" in client.text()
    assert "Abrir página de pago" not in client.raw_text()

    # El pago trae payment_id desde su creación: conciliable sin webhooks
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id
        assert payment.invoice_id is None
        assert payment.invoice_url is None
        pid = payment.payment_id
        order_id = payment.order_id

    # «Verificar pago» antes de pagar: sin confirmación, pedido intacto
    await client.press("Ya pagué")
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"

    # La red confirma el pago (sin IPN): la consulta oficial lo detecta
    env.np.settle_payment(pid, "finished")
    await client.press("Actualizar estado")
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "finished"


async def test_pago_directo_recuperado_por_conciliador_tras_reinicio(env):
    """Sin dominio ni IPN: un reinicio no pierde el pago (conciliación por consulta)."""
    from app.services.scheduler import Reconciler

    await seed_catalog(env)
    user = await make_user(env, 610)
    env.settings.public_base_url = ""
    async with env.sm() as session:
        await env.container.bundle(session).settings_svc.set("live_orders_enabled", True)
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, await bundle.catalog.get_by_provider_id("residential-lite"), 5, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order, "btc")
        await session.commit()
        pid, order_id = payment.payment_id, order.id

    # El cliente paga mientras el bot está caído; al arrancar, concilia
    env.np.settle_payment(pid, "finished")
    report = await Reconciler(env.container).tick()
    assert report["payments"]["checked"] >= 1
    assert report["payments"]["paid"] >= 1
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"


async def test_moneda_obligatoria_sin_dominio_a_nivel_servicio(env):
    """Sin dominio, «auto» se rechaza claramente y no deja pedidos colgados."""
    await seed_catalog(env)
    user = await make_user(env, 611)
    env.settings.public_base_url = ""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        with pytest.raises(CurrencyRequiredError):
            await bundle.payments.create_invoice_for_order(order, None)
        # Ningún pago a medias: el pedido sigue esperando y sin facturas
        assert (await session.execute(select(func.count(Payment.id)))).scalar_one() == 0
        # Con moneda explícita sí funciona, y reutiliza el mismo pedido
        payment = await bundle.payments.create_invoice_for_order(order, "btc")
        assert payment.payment_id
        await session.commit()
        assert (await session.execute(select(func.count(Payment.id)))).scalar_one() == 1
        assert order.status == "awaiting_payment"


async def test_producto_fuera_del_estante_no_se_vende(env):
    """botShelf=false (campo oficial): el sincronizador lo marca no vendible."""
    await seed_catalog(env)
    async with env.sm() as session:
        row = (
            await session.execute(
                select(Product).where(Product.provider_product_id == "scraper-api-credits")
            )
        ).scalar_one()
        assert row.available is False  # fuera del estante del bot
        row.enabled = True  # aunque un admin lo habilite: sigue sin venderse
        await session.commit()
        bundle = env.container.bundle(session)
        sellable = await bundle.catalog.list_sellable(row.category)
        assert all(p.provider_product_id != "scraper-api-credits" for p in sellable)


async def test_toggle_live_prevuelo_en_produccion_bloquea_sin_credenciales(env, monkeypatch):
    """En producción, activar el gate exige pasar el pre-vuelo de solo lectura."""
    from tests.integration.test_np_auth_and_env import RejectingNp

    await seed_catalog(env)
    env.settings.app_env = "production"
    env.container.np = RejectingNp(403)  # pasarela sin autenticar (403 real)
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Mantenimiento")
    # El gate arranca ON (fixture): apagar no requiere pre-vuelo
    await admin.press("Aprovisionamiento")
    assert admin.answers_with("Aprovisionamiento real: OFF")
    # Activarlo con la pasarela rota: pre-vuelo fallido, el gate NO se activa
    await admin.press("Aprovisionamiento")
    assert admin.answers_with("Pre-vuelo fallido")
    assert "Pre-vuelo comercial fallido" in admin.text()
    assert "HTTP 403" in admin.text()
    await admin.press("Mantenimiento")
    assert "⛔ OFF" in admin.text()


async def test_toggle_live_prevuelo_pasa_con_integraciones_sanos(env, monkeypatch):
    """Pre-vuelo superado (pasarela ok + proveedor live verificado): gate ON."""
    await seed_catalog(env)
    env.settings.app_env = "production"
    env.settings.hproxy_api_mode = "live"
    env.settings.hproxy_api_key = "hp-key-de-prueba"
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Mantenimiento")
    await admin.press("Aprovisionamiento")  # OFF
    assert admin.answers_with("Aprovisionamiento real: OFF")
    await admin.press("Aprovisionamiento")  # pre-vuelo (mock hproxy get_me ok) → ON
    assert admin.answers_with("Aprovisionamiento real: ON")


async def test_cotizacion_live_obligatoria_sin_caida_a_costo_sincronizado(env):
    """Modo live: si el proveedor no cotiza, no se vende (nada de precios obsoletos)."""
    await seed_catalog(env)
    user = await make_user(env, 612)
    env.settings.hproxy_api_mode = "live"
    env.settings.hproxy_api_key = "hp-key-de-prueba"

    class ProveedorCaido(MockHProxyClient):
        async def quote_price(self, *args, **kwargs):
            raise HProxyError("proveedor caído (503)")

    env.container.hproxy = ProveedorCaido()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        with pytest.raises(OrderError) as excinfo:
            await bundle.orders.create_order(user, product, 5, terms_version="t")
        assert "cotización vigente" in str(excinfo.value)
        # Ningún pedido se creó con el costo sincronizado (posiblemente demo)
        assert (await session.execute(select(func.count(Order.id)))).scalar_one() == 0


async def test_catalogo_comercial_sin_etiquetas_ficticias(env, monkeypatch):
    """v1.3.1: el catálogo comercial no lleva etiquetas de datos ficticios.

    El modo simulado quedó fuera de la app (v1.3.0: el arranque se niega sin
    modo live), así que la pantalla del cliente ya no distingue modos: solo
    muestra información real. Con el gate apagado, el único aviso es el
    honesto de pre-activación (pagos no aceptados).
    """
    from app.services.settings_service import SettingsService

    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 613)
    await client.start()
    await client.press("Comprar proxies")
    assert "DEMO" not in client.text()
    assert "simulado" not in client.text()

    # Gate apagado: el catálogo anuncia la pre-activación honesta.
    async with env.sm() as session:
        await SettingsService(session, env.settings).set("live_orders_enabled", False)
        await session.commit()
    await client.press("Volver al menú")
    await client.press("Comprar proxies")
    assert "Pre-activación" in client.text()
    assert "no acepta pagos" in client.text()


async def test_mantenimiento_etiqueta_saldo_simulado_y_entorno(env, monkeypatch):
    """Mantenimiento: saldo SIMULADO vs comercial, catálogo DEMO y entorno con URL."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Mantenimiento")
    assert "SIMULADO — proveedor mock" in admin.text()
    assert "catálogo DEMO" in admin.text()
    assert "Entorno NOWPayments: sandbox" in admin.text()
    assert "api-sandbox.nowpayments.io" in admin.text()


async def test_sin_monedas_configuradas_el_selector_usa_las_de_la_pasarela(env, monkeypatch):
    """v1.2.1: sin lista de monedas propia y sin dominio, el selector de moneda
    usa las monedas del comercio según la pasarela (GET /merchant/coins, solo
    lectura): la primera compra no queda en callejón sin salida."""
    await seed_catalog(env)
    env.settings.public_base_url = ""  # sin dominio → pago directo
    # SIN _enable_currencies: la tienda no tiene monedas configuradas

    client = await make_client(env, monkeypatch, 620)
    await client.start()
    await _walk_to_currency_screen(client)
    assert "Elige la criptomoneda de pago" in client.text()
    assert "Elegir moneda al pagar" not in client.raw_text()  # sin «auto»

    # El selector ofrece las monedas del comercio (mock: btc/eth/usdt/usdc/xmr/ton)
    await client.press("BTC")
    assert "Factura de pago" in client.text()
    assert "Dirección de pago" in client.text()
    assert "Dirección de pago" in client.text()

    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id  # directo: consultable sin webhooks
        env.np.settle_payment(payment.payment_id, "finished")

    await client.press("Ya pagué")
    async with env.sm() as session:
        order = (await session.get(Order, payment.order_id))
        assert order.status == "completed"
