"""Regresiones v1.6.0 — factura alojada SIEMPRE (único formato de pago).

Requisito comercial: ninguna ausencia de dominio público puede cambiar la
interfaz a pagos directos dentro de Telegram. La documentación oficial de
NOWPayments (colección API oficial) confirma la compatibilidad:
- POST /v1/invoice: `pay_currency` e `ipn_callback_url` son OPCIONALES; si
  `pay_currency` no se indica, «can be chosen on the invoice_url»; la
  respuesta trae `invoice_url` (enlace individual de pago).

v1.6.8: el listado GET /v1/payment/?invoiceId= (exige JWT del panel) dejó de
usarse; el pago se descubre por el IPN firmado (callback por factura o
configurado a nivel de panel) y la minería de webhook_events.

Limitación real gestionada: sin PUBLIC_BASE_URL la factura nace SIN callback,
así que la confirmación llega al pulsar «Ya pagué» (tras un evento IPN ya
recibido), por el conciliador periódico o por la recuperación manual.

Sin cobros reales: todo contra los simuladores; el gate de aprovisionamiento
y los controles comerciales quedan intactos.
"""

from __future__ import annotations

import json

from sqlalchemy import select

from app.db.models import Order, Payment, WebhookEvent
from app.integrations.nowpayments import NpError
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client


async def _walk_to_factura(client, *, qty: int = 5):
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    for _ in range(qty - 1):
        await client.press("+")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")


# ------------------------------------------------------- factura alojada siempre


async def test_factura_alojada_con_enlace_individual(env, monkeypatch):
    """Al aceptar la cotización: factura alojada con «💳 Pagar ahora».

    La llamada a POST /v1/invoice se hace SIN pay_currency (la moneda se
    elige en la página de NOWPayments) y SIN depender del dominio público.
    """
    await seed_catalog(env)
    seen: dict = {}
    original = env.np.create_invoice

    async def spy(**kwargs):
        seen.update(kwargs)
        return await original(**kwargs)

    env.np.create_invoice = spy

    client = await make_client(env, monkeypatch, 401)
    await client.start()
    await _walk_to_factura(client)

    # Factura alojada: enlace individual en el botón «💳 Pagar ahora».
    assert "Factura de pago" in client.text()
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]
    # POST /v1/invoice SIN pay_currency: la moneda se elige en la página.
    assert seen.get("pay_currency") is None
    assert seen["price_currency"] == "usd"

    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.invoice_id and payment.invoice_url
        assert payment.pay_currency is None
        assert payment.payment_id is None  # llega por IPN o por descubrimiento


async def test_ninguna_pantalla_del_flujo_muestra_pagos_directos(env, monkeypatch):
    """Sin PUBLIC_BASE_URL: ni selector de criptomonedas, ni direcciones de
    wallet, ni instrucciones de transferencia en NINGUNA pantalla del flujo."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    env.np.defer_invoice_payment = True

    client = await make_client(env, monkeypatch, 402)
    await client.start()
    await _walk_to_factura(client)

    text = client.text()
    assert "Factura de pago" in text
    for prohibido in (
        "Elige la criptomoneda",
        "Dirección de pago",
        "Envía exactamente",
        "pay_address",
        "Elegir moneda al pagar",
        "importe mínimo",
    ):
        assert prohibido not in text, prohibido
    # Ningún botón de criptomoneda o red: la moneda se elige en la página.
    labels = [b.get("text") or "" for b in client.buttons()]
    assert not any(t in {"BTC", "ETH", "USDT"} or "BEP20" in t for t in labels), labels
    # Y ninguna dirección de wallet viaja en los datos crudos del mensaje.
    assert "mock_btc_addr" not in client.raw_text()


async def test_callback_de_moneda_de_versiones_anteriores_no_rompe(env, monkeypatch):
    """opt:currency:* (botón de moneda de v1.5.x): sin crash ni factura."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 403)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    before = client.text()
    await client.press_data("opt:currency:3:btc")
    assert client.text() == before
    async with env.sm() as session:
        assert (await session.execute(select(Payment))).scalars().first() is None
    # El bot sigue operativo.
    await client.press("Elegir cantidad")
    assert "cantidad" in client.text().lower()


# ---------------------------------------- verificación tras el callback IPN


async def test_ya_pague_y_verificacion_por_ipn_recibido(env, monkeypatch):
    """Sin dominio propio (factura sin callback): «Ya pagué» responde con el
    mensaje honesto «sin actividad» mientras no haya eventos IPN. Cuando el
    callback llega (p. ej. configurado a nivel de panel), el payment_id queda
    en webhook_events y la verificación por GET /payment/{id} completa."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    env.np.defer_invoice_payment = True

    client = await make_client(env, monkeypatch, 404)
    await client.start()
    await _walk_to_factura(client)

    # Aún sin elegir moneda en la página: sin actividad de pago, sin crash.
    await client.press("Ya pagué")
    assert "Todavía no consta actividad de pago" in client.text()

    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id
        order_id = payment.order_id

    # El cliente eligió BTC en la página de NOWPayments y pagó. El callback
    # IPN (firma válida) se entrega y adjunta el payment_id al registro local.
    pid = env.np.choose_currency_on_page(invoice_id, "btc")
    env.np.settle_payment(pid, "finished")
    payload, sig = env.np.ipn_payload_for_payment(pid, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert result["status"] == "processed"

    # La pantalla ya es de estado: se actualiza desde «Actualizar estado».
    await client.press("Actualizar estado")
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id == pid
        assert payment.payment_status == "finished"
        assert payment.pay_currency == "btc"


async def test_verificacion_con_api_caida_no_rompe_el_bot(env, monkeypatch):
    """Si GET /payment/{id} falla (API caída) tras un evento IPN recibido:
    nota honesta al cliente y pedido intacto — sin excepciones sin gestionar."""
    await seed_catalog(env)
    env.settings.public_base_url = ""
    env.np.defer_invoice_payment = True

    client = await make_client(env, monkeypatch, 405)
    await client.start()
    await _walk_to_factura(client)

    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id

    # El pago existe (moneda elegida en la página) y su IPN ya se recibió:
    # el payment_id quedó adjuntado al registro local.
    pid = env.np.choose_currency_on_page(invoice_id, "btc")
    payload, sig = env.np.ipn_payload_for_payment(pid, "waiting")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()

    async def boom(payment_id: str):
        raise NpError("API caída (simulada)", status_code=503)

    env.np.get_payment = boom
    await client.press("Volver al menú")
    await client.press("Mis pedidos")
    objetivo = next(b for b in client.buttons() if "Ver estado" in b.get("text", ""))
    await client.press(objetivo["text"])
    # v1.6.6 (BUG-03): un fallo de la pasarela YA NO se presenta como
    # «todavía no consta actividad de pago» (eso solo es cierto para una
    # consulta EXITOSA sin pagos): el cliente ve la advertencia honesta y
    # no vuelve a pagar por un error de verificación.
    assert "No pudimos verificar tu pago" in client.text()
    assert "no vuelvas a pagar" in client.text()
    assert "Todavía no consta actividad de pago" not in client.text()
    async with env.sm() as session:
        orders = list((await session.execute(select(Order))).scalars())
        assert orders and orders[0].status == "awaiting_payment"


async def test_conciliador_periodico_minia_el_pago_recibido(env):
    """Sin dominio: un evento IPN ya recibido (firma válida, registrado sin
    poder adjuntarse — carrera de llegada) es descubierto por la minería del
    conciliador periódico, que verifica por GET /payment/{id} y completa la
    entrega aunque el cliente nunca pulse «Ya pagué»."""
    from app.services.scheduler import Reconciler

    await seed_catalog(env)
    user_row = None
    from tests.conftest import make_user

    user_row = await make_user(env, 406)
    env.settings.public_base_url = ""
    env.np.defer_invoice_payment = True
    async with env.sm() as session:
        await env.container.bundle(session).settings_svc.set("live_orders_enabled", True)
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user_row, product, 5, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        order_id = order.id
        assert payment.payment_id is None

    pid = env.np.choose_currency_on_page(payment.invoice_id, "eth")
    env.np.settle_payment(pid, "finished")
    # Evento IPN ya entregado y registrado con firma válida, SIN adjuntar.
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        session.add(WebhookEvent(
            source="nowpayments", event_type="waiting",
            external_id=payment.invoice_id, dedup_key=f"race-v160-{payment.invoice_id}",
            signature_valid=True, status="ignored", error="unknown_payment",
            payload={"invoice_id": payment.invoice_id, "payment_id": pid,
                     "payment_status": "waiting", "pay_currency": "eth",
                     "order_id": order.number},
        ))
        await session.commit()

    report = await Reconciler(env.container).tick()
    assert report["payments"]["discovered"] >= 1
    assert report["payments"]["paid"] >= 1
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"


# --------------------------------------------------------- IPN sigue intacto


async def test_con_dominio_publico_el_ipn_sigue_completando(env):
    """Con PUBLIC_BASE_URL, el IPN firmado sigue completando el pedido sin
    esperar a «Ya pagué» (camino instantáneo de producción, sin cambios)."""
    from tests.conftest import make_user

    await seed_catalog(env)
    user = await make_user(env, 407)
    invoice_id, outcome = await __import__(
        "tests.conftest", fromlist=["make_paid_order"]
    ).make_paid_order(env, user, quantity=5, enable_live=True)
    assert invoice_id
    assert outcome["status"] == "processed"
    async with env.sm() as session:
        payment = (await session.execute(
            select(Payment).where(Payment.invoice_id == invoice_id)
        )).scalar_one()
        order = await session.get(Order, payment.order_id)
        assert order.status == "completed"
