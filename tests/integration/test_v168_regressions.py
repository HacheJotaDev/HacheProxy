"""Regresiones v1.6.8 — NOWPayments modelo BotUlp: solo API Key + IPN Secret.

Arquitectura final (requisito del titular, contrastada con la documentación
oficial de NOWPayments):
- POST /v1/invoice → factura alojada (solo x-api-key): NUNCA se envía
  `pay_currency` — el cliente recibe el enlace y elige LIBREMENTE cualquier
  criptomoneda en la página de NOWPayments (flujo original v1.6.5 intacto).
- IPN firmado (HMAC-SHA512 + IPN Secret) → la ÚNICA vía automática por la
  que llega el payment_id (el listado GET /v1/payment/?invoiceId= exige JWT
  del panel: NO se usa ni existe en el cliente).
- GET /v1/payment/{id} → verificación financiera (solo x-api-key).
- Conciliador y recuperación manual → intactos, sin credenciales del panel.

NO hay email/contraseña del panel, NO hay moneda fija, NO hay nuevas
credenciales obligatorias. Todas las pruebas usan respuestas SIMULADAS
(mock + httpx.MockTransport): sin cargos ni compras reales.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.config import build_settings
from app.db.models import AuditLog, LedgerEntry, Order, Payment, WebhookEvent
from app.integrations.nowpayments.client import NowPaymentsClient
from app.services.scheduler import Reconciler
from tests.conftest import make_user, seed_catalog
from tests.integration.tg_client import make_client


async def _pedido_con_factura(env, telegram_id: int, *, defer: bool = True):
    """Pedido awaiting_payment con factura alojada (sin pago iniciado)."""
    await seed_catalog(env)
    user = await make_user(env, telegram_id)
    env.np.defer_invoice_payment = defer
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        return order.id, payment.invoice_id


async def _comprar_hasta_factura(client):
    """Recorrido completo de compra hasta la pantalla de factura."""
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")


# ------------------------------------- flujo v1.6.5 intacto: moneda libre en la página


async def test_factura_nunca_fija_moneda_y_queda_sin_payment_id(env):
    """Flujo v1.6.5 EXACTO: POST /v1/invoice sin `pay_currency` — el cliente
    elige la criptomoneda en la página. El pago NO se pre-crea: su payment_id
    llegará por el IPN firmado (la página crea el pago al elegir moneda)."""
    await seed_catalog(env)
    user = await make_user(env, 680)
    env.np.defer_invoice_payment = True
    visto: dict = {}
    original = env.np.create_invoice

    async def spy(**kwargs):
        visto.update(kwargs)
        return await original(**kwargs)

    env.np.create_invoice = spy
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        order_id = order.id
        invoice_id = payment.invoice_id

    assert "pay_currency" not in visto  # NUNCA se fija moneda
    assert visto["price_currency"] == "usd"
    assert visto["ipn_callback_url"]  # hay PUBLIC_BASE_URL → callback presente
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.invoice_id == invoice_id
        assert payment.payment_id is None  # llega POR IPN, no desde la creación
        assert payment.pay_currency is None
        assert payment.raw_payload.get("mode") == "invoice"
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"
        acciones = {a.action: a for a in (await session.execute(select(AuditLog))).scalars()}
        assert acciones["payment.invoice_created"].data.get("ipn_callback") is True
        assert "payment_id_known" not in acciones["payment.invoice_created"].data


async def test_compra_completa_sin_email_ni_contrasena(env, monkeypatch):
    """Flujo completo en Telegram SIN credenciales del panel: creación →
    factura (misma UX, «Pagar ahora») → el cliente elige moneda en la página →
    IPN «waiting» trae el payment_id → pago finished → verificación auténtica
    con GET /v1/payment/{id} → pedido completado. El listado GET /v1/payment/
    NO existe en el cliente (garantía arquitectónica)."""
    assert not hasattr(type(env.np), "list_payments_by_invoice")  # eliminado
    await seed_catalog(env)
    env.np.defer_invoice_payment = True  # el pago solo existe tras elegir moneda

    client = await make_client(env, monkeypatch, 681)
    await client.start()
    await _comprar_hasta_factura(client)
    # Experiencia de pago PRESERVADA: misma pantalla de factura y «Pagar ahora»
    assert "Factura de pago" in client.text()
    assert client.has_button("Pagar ahora")
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id is None  # aún: la moneda no se ha elegido
        invoice_id = payment.invoice_id
        order_id = payment.order_id

    # El cliente elige LTC en la página de NOWPayments: la pasarela crea el
    # pago y el IPN firmado «waiting» entrega el payment_id al bot.
    pid = env.np.choose_currency_on_page(invoice_id, "ltc")
    payload_wait, sig_wait = env.np.ipn_payload_for_payment(pid, "waiting")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload_wait).encode(), sig_wait)
        await session.commit()
    assert result["status"] == "processed"
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id == pid  # adjuntado por el IPN firmado
        assert payment.pay_currency == "ltc"
        assert payment.payment_status == "waiting"
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"  # aún no pagado

    # El pago se confirma en la red: finished. «Ver estado» verifica por
    # GET /v1/payment/{id} (la misma verificación que «Ya pagué»).
    env.np.settle_payment(pid, "finished")
    await client.press("Volver al menú")
    await client.press("Mis pedidos")
    objetivo = next(b for b in client.buttons() if "Ver estado" in b.get("text", ""))
    await client.press(objetivo["text"])
    assert "Pago verificado" in client.text()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "finished"


async def test_ya_pague_minia_eventos_ipn_y_completa(env):
    """Sin payment_id conocido: «Ya pagué» MINA los webhook_events firmados ya
    recibidos (sin red ni credenciales del panel), descubre el payment_id y
    verifica con GET /v1/payment/{id}. Es la vía v1.6.8 cuando el callback se
    registró (firma válida) sin poder adjuntarse al registro local — p. ej.
    el IPN llegó antes de la transacción local de la factura (carrera)."""
    order_id, invoice_id = await _pedido_con_factura(env, 682)
    pid = env.np.choose_currency_on_page(invoice_id, "btc")
    env.np.settle_payment(pid, "finished")

    # Evento IPN ya entregado por la pasarela y registrado con firma válida,
    # pero SIN adjuntar al registro local (carrera de llegada).
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        session.add(WebhookEvent(
            source="nowpayments", event_type="waiting",
            external_id=invoice_id, dedup_key=f"race-{invoice_id}",
            signature_valid=True, status="ignored", error="unknown_payment",
            payload={"invoice_id": invoice_id, "payment_id": pid,
                     "payment_status": "waiting", "pay_currency": "btc",
                     "order_id": order.number},
        ))
        await session.commit()
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id is None  # el callback no pudo adjuntarse

    # El cliente pulsa «Ya pagué»: la minería de webhook_events entrega el
    # payment_id y la verificación oficial completa el pedido.
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        outcome = await bundle.payments.check_order_payment(order)
        await session.commit()
    assert outcome == "paid"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id == pid
        assert payment.payment_status == "finished"
        assert payment.pay_currency == "btc"


# ---------------------------------------- minería de webhook_events (única vía)


async def test_mineria_webhook_events_adopta_el_hermano_finished(env):
    """El cliente reintenta en la página y paga OTRO intento: los IPN
    entregados (webhook_events firmados) contienen AMBOS payment_ids.
    «Ya pagué» mina los eventos, adopta el hermano «finished» y verifica por
    GET /v1/payment/{id} — nunca cuenta el pago quedado en waiting."""
    order_id, invoice_id = await _pedido_con_factura(env, 683)

    # 1er intento: el cliente elige moneda; IPN «waiting» adjunta ese payment_id
    p1 = env.np.choose_currency_on_page(invoice_id, "ltc")
    payload_wait, sig_wait = env.np.ipn_payload_for_payment(p1, "waiting")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload_wait).encode(), sig_wait)
        await session.commit()

    # 2º intento: la página genera otro pago y ESTE se paga (finished)
    p2 = env.np.add_invoice_payment(invoice_id, "finished", currency="ltc", actually_paid=1.0)
    payload_fin, sig_fin = env.np.ipn_payload_for_payment(p2, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload_fin).encode(), sig_fin)
        await session.commit()
    assert result["status"] == "processed"  # el IPN finished no se pierde

    # «Ya pagué»: el pago conocido sigue waiting → mina y adopta el finished
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        outcome = await bundle.payments.check_order_payment(order)
        await session.commit()
    assert outcome == "paid"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id == p2
        assert payment.payment_status == "finished"
        assert payment.raw_payload.get("adopted_sibling", {}).get("from_payment_id") == p1
        revenues = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        assert len(revenues) == 1


# --------------------------------------------- conciliador sin credenciales del panel


async def test_conciliador_concilia_por_payment_id_con_solo_api_key(env):
    """Sin credenciales del panel, el conciliador verifica cada pago por
    GET /v1/payment/{id} (solo API key): concilia el pagado y deja el abierto
    en curso, sin errores de autenticación. Los payment_id llegaron por los
    IPN firmados (nunca desde la creación: la moneda se elige en la página)."""
    await seed_catalog(env)
    user = await make_user(env, 684)
    ids: list[tuple[str, str]] = []
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        for _ in range(2):
            order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
            payment = await bundle.payments.create_invoice_for_order(order)
            ids.append((payment.invoice_id, None))
        await session.commit()
    # IPN «waiting» por factura: el callback firmado entrega el payment_id
    for invoice_id, _pid in ids:
        payload, sig = env.np.build_ipn_payload(invoice_id, "waiting")
        async with env.sm() as session:
            bundle = env.container.bundle(session)
            await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
            await session.commit()
    async with env.sm() as session:
        pagos = {p.invoice_id: p for p in (await session.execute(select(Payment))).scalars()}
        ids = [(iid, pagos[iid].payment_id) for iid, _ in ids]
        assert all(pid for _iid, pid in ids)
    env.np.settle_payment(ids[1][1], "finished")

    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    stats = report["payments"]
    assert stats["paid"] >= 1
    assert stats["errors"] == 0
    assert "error_kinds" not in stats
    async with env.sm() as session:
        pagos = {p.invoice_id: p for p in (await session.execute(select(Payment))).scalars()}
        assert pagos[ids[1][0]].payment_status == "finished"
        assert pagos[ids[0][0]].payment_status == "waiting"  # sigue abierto
        orders = (await session.execute(select(Order).order_by(Order.id))).scalars().all()
        assert orders[1].status == "completed"
        assert orders[0].status == "awaiting_payment"


async def test_conciliador_sin_eventos_ipn_no_falsa_errores(env):
    """Facturas sin payment_id y sin eventos IPN firmados: NO son errores —
    el conciliador las contabiliza como «sin vía de descubrimiento» y
    continúa (el pago llegará por IPN o recuperación manual). Antes (v1.6.5)
    este mismo camino respondía 401 «Authorization header is empty»."""
    await _pedido_con_factura(env, 685)  # defer=True: sin pago iniciado
    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    stats = report["payments"]
    assert stats.get("no_discovery", 0) >= 1
    assert stats["errors"] == 0
    assert "error_kinds" not in stats
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "awaiting_payment"


# ------------------------------------- recuperación de facturas históricas


async def test_admin_recupera_pago_con_payment_id_autentico(env):
    """El pedido del incidente (pendiente, payment_id desconocido localmente,
    parcial ACEPTADO en el panel → finished): el admin aporta el payment_id
    auténtico; se verifica contra la API (solo API key), se exige asociación
    con la factura y el pedido se concilia. Sin nueva factura, sin re-pago,
    sin editar la base de datos a mano y sin email/contraseña."""
    order_id, invoice_id = await _pedido_con_factura(env, 686)
    pid = env.np.choose_currency_on_page(invoice_id, "ltc")
    env.np.settle_payment(pid, "finished", actually_paid=0.5)  # parcial aceptado

    admin = await make_user(env, 999, role="admin")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        result = await bundle.payments.recover_order_payment(order, pid, actor_id=admin.telegram_id)
        await session.commit()
    assert result["ok"] is True
    assert result["outcome"] == "paid"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id == pid
        assert payment.payment_status == "finished"
        assert payment.invoice_id == invoice_id  # la MISMA factura
        assert len((await session.execute(select(Payment))).scalars().all()) == 1
        acciones = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "payment.recovered_manual" in acciones
        assert "payment.partial_accepted" in acciones
    assert any("parcial aceptado" in m.lower() for m in env.notifier.admin_messages)


async def test_admin_rechaza_payment_id_ajeno(env):
    """Un payment_id que existe en NOWPayments pero pertenece a OTRA factura /
    pedido se RECHAZA: nada se modifica y el rechazo queda auditado."""
    order_id, _invoice = await _pedido_con_factura(env, 687)

    # Un pago auténtico de OTRA factura (otro pedido/proyecto)
    inv_ajena = await env.np.create_invoice(
        price_amount=1.0, price_currency="usd", order_id="HJ-OTRO-999"
    )
    pid_ajeno = env.np.choose_currency_on_page(inv_ajena.invoice_id, "btc")
    env.np.settle_payment(pid_ajeno, "finished")

    admin = await make_user(env, 999, role="admin")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        result = await bundle.payments.recover_order_payment(order, pid_ajeno, actor_id=admin.telegram_id)
        await session.commit()
    assert result["ok"] is False
    assert result["reason"] == "no_asociado"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id is None
        acciones = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "payment.recover_rejected" in acciones
        assert "payment.recovered_manual" not in acciones


async def test_panel_recuperacion_pedido_en_revision(env, monkeypatch):
    """Panel — pedido del incidente EN REVISIÓN (parcial pendiente ya en la
    base, payment_id adjuntado por el IPN): el admin pulsa «Adjuntar
    payment_id», envía el id y el bot re-verifica contra la API; al estar
    «finished» (parcial aceptado en el panel) el pedido se concilia."""
    order_id, invoice_id = await _pedido_con_factura(env, 688)
    pid = env.np.choose_currency_on_page(invoice_id, "ltc")
    payload, sig = env.np.build_ipn_payload(invoice_id, "partially_paid", actually_paid=0.5)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    env.np.set_status(invoice_id, "finished", actually_paid=0.5)  # el comercio acepta

    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Alertas")
    await admin.press("Pedido HJ-")
    await admin.press("Adjuntar payment_id")
    assert "Recuperar pago NOWPayments" in admin.text()
    await admin.send(pid)
    assert "Pago verificado" in admin.text()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "finished"


async def test_panel_recuperacion_pedido_pendiente_antiguo(env, monkeypatch):
    """Panel — pedido awaiting_payment antiguo (lista de alertas): el botón
    «🧾 Recuperar pago» abre la misma recuperación verificada."""
    order_id, invoice_id = await _pedido_con_factura(env, 689)
    pid = env.np.choose_currency_on_page(invoice_id, "ltc")
    env.np.settle_payment(pid, "finished")
    # Antigüedad ≥ 2 h para que aparezca en «Pagos antiguos sin confirmar»
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        order.created_at = datetime.now(timezone.utc) - timedelta(hours=3)
        await session.commit()

    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Alertas")
    await admin.press("Recuperar pago")
    await admin.send(pid)
    assert "Pago verificado" in admin.text()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"


# ------------------------------------------------------------- cliente HTTP


async def test_cliente_real_invoice_solo_api_key_y_sin_moneda(monkeypatch):
    """Garantía HTTP: POST /v1/invoice y GET /v1/payment/{id} se envían con
    x-api-key, SIN cabecera Authorization y el cuerpo de la factura NUNCA
    lleva `pay_currency` (ni `fixed_rate`, el 400 real de v1.6.1)."""
    vistas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        vistas.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/invoice"):
            assert request.headers.get("x-api-key") == "clave-de-prueba"
            assert "authorization" not in {k.lower() for k in request.headers.keys()}
            body = json.loads(request.content.decode())
            assert body["order_id"] == "HJ-1"
            assert "pay_currency" not in body
            assert "fixed_rate" not in body
            return httpx.Response(200, json={
                "id": 123, "invoice_url": "https://np.demo/pay/123",
                "order_id": "HJ-1", "price_amount": 1.0, "price_currency": "usd",
                "status": "waiting",
            })
        if request.url.path.endswith("/payment/123"):
            assert request.headers.get("x-api-key") == "clave-de-prueba"
            assert "authorization" not in {k.lower() for k in request.headers.keys()}
            return httpx.Response(200, json={
                "payment_id": 123, "invoice_id": 123,
                "payment_status": "finished", "price_amount": 1.0,
                "price_currency": "usd", "pay_currency": "ltc",
                "actually_paid": 0.011, "order_id": "HJ-1",
            })
        raise AssertionError(f"Ruta inesperada: {request.url.path}")

    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: original_client(transport=transport, **kw),
    )
    np = NowPaymentsClient("clave-de-prueba", "https://api-sandbox.nowpayments.io/v1")
    try:
        invoice = await np.create_invoice(
            price_amount=1.0, price_currency="usd", order_id="HJ-1",
            ipn_callback_url="https://bot.example.com/webhook/nowpayments/tok",
        )
        assert invoice.invoice_id == "123"
        estado = await np.get_payment("123")
        assert estado.effective_status == "finished"
        assert vistas == ["POST /v1/invoice", "GET /v1/payment/123"]
    finally:
        await np.aclose()


# ------------------------------------------------------- configuración v1.6.8


def test_config_v168_avisa_sin_dominio_o_sin_ipn_secret():
    """Los avisos de arranque orientan a lo que de verdad habilita el
    descubrimiento automático: PUBLIC_BASE_URL (callback IPN) y el IPN
    Secret (firma). NUNCA piden credenciales del panel ni fijan moneda."""
    s = build_settings(_env_file=None, nowpayments_api_key="CLAVE-DEMO")
    msgs = " ".join(s.validate_runtime())
    assert "PUBLIC_BASE_URL" in msgs
    s2 = build_settings(_env_file=None, nowpayments_api_key="CLAVE-DEMO",
                        public_base_url="https://bot.example.com")
    msgs2 = " ".join(s2.validate_runtime())
    assert "NOWPAYMENTS_IPN_SECRET" in msgs2
    # configuración correcta: sin avisos de NOWPayments
    s3 = build_settings(_env_file=None, nowpayments_api_key="CLAVE-DEMO",
                        public_base_url="https://bot.example.com",
                        nowpayments_ipn_secret="secreto-demo")
    msgs3 = " ".join(s3.validate_runtime())
    assert "PUBLIC_BASE_URL vacío" not in msgs3
    assert "NOWPAYMENTS_IPN_SECRET vacío" not in msgs3
    # sin clave API: tampoco hay avisos (modo mock)
    assert "PUBLIC_BASE_URL vacío" not in " ".join(build_settings(_env_file=None).validate_runtime())
    for texto in (msgs, msgs2, msgs3):
        assert "CLAVE-DEMO" not in texto and "secreto-demo" not in texto


@pytest.mark.parametrize("campo", ["pay_currency", "auth_email", "auth_password"])
def test_config_v168_sin_variables_de_moneda_ni_panel(campo):
    """Garantía: NO existen variables para fijar moneda ni para credenciales
    del panel — el modelo BotUlp solo tiene API Key + IPN Secret."""
    assert not hasattr(build_settings(_env_file=None), f"nowpayments_{campo}")
