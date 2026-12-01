"""Regresiones v1.2.0: pago directo sin dominio, puertas comerciales y
catálogo demo/comercial.

Contexto (documentación oficial de NOWPayments + HProxy, solo lectura):
- POST /v1/invoice: `pay_currency` e `ipn_callback_url` son OPCIONALES; la
  respuesta trae `invoice_url` (enlace individual). La criptomoneda se elige
  en la PÁGINA de la factura, no dentro de Telegram (v1.6.0).
- v1.6.8: el listado GET /v1/payment/?invoiceId= (exige JWT del panel) NO se
  usa; el pago se descubre por el IPN firmado y la minería de eventos.
- GET /v1/invoice/{id} sigue sin existir (v1.2.0, 404 verificado).
- La spec oficial de HProxy (hproxy.com/api/v1/openapi.json) define botShelf
  (productos fuera del estante del bot), price_changed (409, nada cobrado),
  already_applied (409 de crédito = éxito idempotente) y get_me (sondeo
  canónico de clave, con scopes).
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.db.models import Order, Payment, Product, WebhookEvent
from app.integrations.hproxy.mock import MockHProxyClient
from app.integrations.hproxy.schemas import HProxyError
from app.services.orders import OrderError
from tests.conftest import make_user, seed_catalog
from tests.integration.tg_client import make_client


async def _walk_to_factura(client):
    """v1.6.0: al aceptar los términos se genera DIRECTAMENTE la factura
    alojada (la criptomoneda se elige en la página de NOWPayments)."""
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    for _ in range(4):  # 5 GB
        await client.press("+")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")  # términos → factura alojada


async def _enable_currencies(env, currencies=("btc", "eth")):
    from app.services.settings_service import SettingsService

    async with env.sm() as session:
        await SettingsService(session, env.settings).set(
            "nowpayments_enabled_currencies", list(currencies)
        )
        await session.commit()


async def test_sin_dominio_factura_alojada_y_descubrimiento(env, monkeypatch):
    """v1.6.0: sin PUBLIC_BASE_URL la factura es ALOJADA igualmente, con su
    enlace individual («💳 Pagar ahora») y SIN direcciones de wallet ni
    instrucciones de transferencia dentro de Telegram. v1.6.8: el pago se
    descubre por el IPN firmado ya recibido (minería de webhook_events) y se
    verifica por consulta (GET /payment/{id}, solo API key) al pulsar
    «Ya pagué» — sin credenciales del panel."""
    await seed_catalog(env)
    env.settings.public_base_url = ""  # sin dominio público: sin callback por factura
    # La página alojada real: el pago NO existe hasta elegir la criptomoneda
    env.np.defer_invoice_payment = True

    client = await make_client(env, monkeypatch, 600)
    await client.start()
    await _walk_to_factura(client)

    # Factura alojada: enlace en el botón y sin NADA de direcciones de wallet
    # ni instrucciones de transferencia dentro de Telegram.
    assert "Factura de pago" in client.text()
    assert "Dirección de pago" not in client.text()
    assert "Envía exactamente" not in client.text()
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]
    # Ni selector de criptomonedas ni pantalla previa: la moneda se elige
    # en la página de NOWPayments, no en Telegram.
    assert "Elige la criptomoneda" not in client.text()

    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.invoice_id
        assert payment.invoice_url
        assert payment.payment_id is None  # aún sin elegir moneda en la página
        invoice_id = payment.invoice_id
        order_id = payment.order_id

    # Antes de elegir moneda en la página: sin actividad de pago (pedido intacto)
    await client.press("Ya pagué")
    assert "Todavía no consta actividad de pago" in client.text()
    async with env.sm() as session:
        assert (await session.get(Order, order_id)).status == "awaiting_payment"

    # El cliente elige la criptomoneda EN LA PÁGINA y paga. El callback IPN
    # (configurado a nivel de panel) llega y queda registrado con firma
    # válida; la verificación inmediata falla (bot sin dominio en ese instante)
    # pero el evento queda en webhook_events para la minería.
    pid = env.np.choose_currency_on_page(invoice_id, "btc")
    env.np.settle_payment(pid, "finished")
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        session.add(WebhookEvent(
            source="nowpayments", event_type="finished",
            external_id=invoice_id, dedup_key=f"panel-{invoice_id}",
            signature_valid=True, status="ignored", error="unknown_payment",
            payload={"invoice_id": invoice_id, "payment_id": pid,
                     "payment_status": "finished", "pay_currency": "btc",
                     "order_id": order.number},
        ))
        await session.commit()

    # «Ya pagué» MINA el evento, descubre el payment_id y verifica con la API oficial
    await client.press("Actualizar estado")
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id == pid
        assert payment.payment_status == "finished"
        assert payment.pay_currency == "btc"


async def test_conciliador_descubre_pago_por_ipn_recibido(env):
    """v1.6.0: sin dominio ni IPN por factura, un reinicio no pierde la entrega:
    el conciliador MINA los webhook_events firmados ya recibidos (callback a
    nivel de panel), verifica por GET /payment/{id} y concilia aunque el
    cliente nunca pulse «Ya pagué» (v1.6.8, sin credenciales del panel)."""
    from app.services.scheduler import Reconciler

    await seed_catalog(env)
    user = await make_user(env, 610)
    env.settings.public_base_url = ""
    env.np.defer_invoice_payment = True
    async with env.sm() as session:
        await env.container.bundle(session).settings_svc.set("live_orders_enabled", True)
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(
            user, await bundle.catalog.get_by_provider_id("residential-lite"), 5, terms_version="t"
        )
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        assert payment.invoice_id and payment.payment_id is None
        order_id = order.id

    # El cliente elige la criptomoneda en la página y paga mientras el bot
    # está caído; el callback IPN queda registrado con firma válida; al
    # arrancar, el conciliador lo mina y concilia.
    pid = env.np.choose_currency_on_page(payment.invoice_id, "usdtbsc")
    env.np.settle_payment(pid, "finished")
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        session.add(WebhookEvent(
            source="nowpayments", event_type="finished",
            external_id=payment.invoice_id, dedup_key=f"panel-{payment.invoice_id}",
            signature_valid=True, status="ignored", error="unknown_payment",
            payload={"invoice_id": payment.invoice_id, "payment_id": pid,
                     "payment_status": "finished", "pay_currency": "usdtbsc",
                     "order_id": order.number},
        ))
        await session.commit()
    report = await Reconciler(env.container).tick()
    assert report["payments"]["discovered"] >= 1
    assert report["payments"]["paid"] >= 1
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        row = (await session.execute(select(Payment))).scalar_one()
        assert row.payment_id == pid
        assert row.pay_currency == "usdtbsc"


async def test_sin_dominio_factura_alojada_sin_moneda_a_nivel_servicio(env):
    """v1.6.0: sin dominio, la factura SE EMITE alojada y SIN moneda (se elige
    en la página de NOWPayments): ya no existe el pago directo ni la moneda
    obligatoria. Un solo Payment, hosted, sin payment_id previo a la página."""
    await seed_catalog(env)
    user = await make_user(env, 611)
    env.settings.public_base_url = ""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        # Llamada SIN moneda (la única forma desde v1.6.0): funciona incluso
        # sin dominio público — la factura alojada no necesita IPN.
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        assert payment.invoice_id          # factura alojada (no pago directo)
        assert payment.invoice_url         # enlace individual de pago
        assert payment.payment_id is None   # aún sin elegir moneda en la página
        assert payment.pay_currency is None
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
    # El gate arranca ON (fixture): apagar no requiere pre-vuelo
    # (v1.6.5: el interruptor vive directo en el dashboard)
    await admin.press("Aprovisionamiento")
    assert admin.answers_with("Aprovisionamiento real: OFF")
    # Activarlo con la pasarela rota: pre-vuelo fallido, el gate NO se activa
    await admin.press("Aprovisionamiento")
    assert admin.answers_with("Pre-vuelo fallido")
    assert "Pre-vuelo comercial fallido" in admin.text()
    assert "HTTP 403" in admin.text()
    # v1.6.5: el estado del gate se ve en el dashboard (sin Mantenimiento)
    await admin.press("‹ Panel")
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


async def test_dashboard_muestra_modo_y_credenciales_muestran_entorno(env, monkeypatch):
    """v1.6.5: sin Mantenimiento, el dashboard muestra lo esencial del
    proveedor (modo SIMULADO/comercial y saldo) y el detalle de la pasarela
    vive en «Credenciales»."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    assert "SIMULADO" in admin.text()
    assert "Saldo proveedor" in admin.text()
    await admin.press("Credenciales")
    assert "Pasarela NOWPayments" in admin.text()
    assert "api-sandbox.nowpayments.io" in admin.text()


async def test_sin_monedas_configuradas_la_compra_funciona(env, monkeypatch):
    """v1.6.0: sin lista de monedas propia (ni del comercio) y sin dominio, la
    compra NO se atasca: la factura alojada se genera igualmente y la
    criptomoneda se elige en la página de NOWPayments (las monedas del
    comercio se gestionan en el panel de NOWPayments, no en el bot)."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    # SIN _enable_currencies: la tienda no tiene monedas configuradas

    client = await make_client(env, monkeypatch, 620)
    await client.start()
    await _walk_to_factura(client)

    # Sin pantallas intermedias: factura alojada con su enlace individual.
    assert "Factura de pago" in client.text()
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]
    assert "Dirección de pago" not in client.text()

    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.invoice_id
        pid = env.np.choose_currency_on_page(payment.invoice_id, "btc")
        env.np.settle_payment(pid, "finished")
        # Callback IPN (nivel panel) ya recibido y registrado con firma válida.
        order = await session.get(Order, payment.order_id)
        session.add(WebhookEvent(
            source="nowpayments", event_type="finished",
            external_id=payment.invoice_id, dedup_key=f"panel-{payment.invoice_id}",
            signature_valid=True, status="ignored", error="unknown_payment",
            payload={"invoice_id": payment.invoice_id, "payment_id": pid,
                     "payment_status": "finished", "pay_currency": "btc",
                     "order_id": order.number},
        ))
        await session.commit()

    await client.press("Ya pagué")
    async with env.sm() as session:
        order = await session.get(Order, payment.order_id)
        assert order.status == "completed"
