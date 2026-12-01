"""Regresiones v1.6.7 — NOWPayments SIN email/contraseña del panel.

Arquitectura objetivo (contrastada con la documentación oficial de NOWPayments):
- POST /v1/invoice            → factura alojada (solo x-api-key) — UX intacta.
- POST /v1/invoice-payment    → «Create payment by invoice» (solo x-api-key):
                                payment_id conocido DESDE LA CREACIÓN.
- GET  /v1/payment/{id}       → estado del pago (solo x-api-key).
- GET  /v1/payment/?invoiceId → listado (exige JWT): queda como RESPALDO
                                OPCIONAL; sin credenciales NO se intenta.
- IPN firmado + conciliador   → intactos; el conciliador ya no necesita JWT.

El email y la contraseña del panel dejan de ser requisitos. Todas las pruebas
usan respuestas SIMULADAS (mock + httpx.MockTransport): sin cargos reales.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.config import build_settings
from app.db.models import AuditLog, LedgerEntry, Order, Payment, WebhookEvent
from app.integrations.nowpayments import NpError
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


# ------------------------------------------------ pago creado desde la factura


async def test_pago_desde_factura_guarda_payment_id_desde_la_creacion(env):
    """NOWPAYMENTS_PAY_CURRENCY configurado → POST /v1/invoice-payment crea el
    pago y el payment_id queda guardado en la factura desde la creación."""
    env.settings.nowpayments_pay_currency = "ltc"
    order_id, invoice_id = await _pedido_con_factura(env, 680, defer=False)
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id and payment.payment_id.startswith("mock_pay_")
        assert payment.pay_currency == "ltc"
        assert payment.invoice_id == invoice_id
        assert payment.raw_payload.get("mode") == "invoice+payment"
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"
        acciones = {a.action: a for a in (await session.execute(select(AuditLog))).scalars()}
        assert acciones["payment.invoice_created"].data["payment_id_known"] is True


async def test_compra_completa_sin_email_ni_contrasena(env, monkeypatch):
    """Flujo completo en Telegram SIN credenciales JWT y SIN llamar jamás al
    listado GET /v1/payment/: creación → factura (misma UX) → pago →
    «Ya pagué» verifica por GET /v1/payment/{id} → pedido completado."""
    env.settings.nowpayments_pay_currency = "ltc"
    env.np.clear_jwt_credentials()
    await seed_catalog(env)

    llamadas_listado = 0

    async def listado_prohibido(invoice_id, *, limit=10):
        nonlocal llamadas_listado
        llamadas_listado += 1
        raise AssertionError("GET /v1/payment/ no debe llamarse sin credenciales")

    env.np.list_payments_by_invoice = listado_prohibido

    client = await make_client(env, monkeypatch, 681)
    await client.start()
    await _comprar_hasta_factura(client)
    # Experiencia de pago PRESERVADA: misma pantalla de factura y «Pagar ahora»
    assert "Factura de pago" in client.text()
    assert client.has_button("Pagar ahora")
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id
        invoice_id = payment.invoice_id

    # El cliente paga (finished en la pasarela) y verifica: «Ver estado»
    # ejecuta la misma verificación auténtica que «Ya pagué» (check_order_payment)
    env.np.settle_payment(payment.payment_id, "finished")
    await client.press("Volver al menú")
    await client.press("Mis pedidos")
    objetivo = next(b for b in client.buttons() if "Ver estado" in b.get("text", ""))
    await client.press(objetivo["text"])
    assert "Pago verificado" in client.text()
    assert llamadas_listado == 0  # jamás se usó el listado con JWT
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "finished"


async def test_invoice_payment_fallido_no_bloquea_la_compra(env, monkeypatch):
    """Si POST /v1/invoice-payment falla (p. ej. moneda bajo el mínimo), la
    compra CONTINÚA en modo factura simple (v1.6.0): la página sigue válida,
    el pago llega por IPN y nada queda colgado."""
    env.settings.nowpayments_pay_currency = "ltc"
    env.np.fail_invoice_payment = True
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 682)
    await client.start()
    await _comprar_hasta_factura(client)
    assert "Factura de pago" in client.text()
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id is None
        assert payment.raw_payload.get("invoice_payment_error")
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "awaiting_payment"
        acciones = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "payment.invoice_payment_failed" in acciones
        invoice_id = payment.invoice_id

    # La factura degradada sigue funcional: el cliente paga vía página (IPN)
    env.np.choose_currency_on_page(invoice_id, "btc")
    env.np.set_status(invoice_id, "finished")
    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert result["status"] == "processed"
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"


async def test_factura_rechazada_por_moneda_fija_reintenta_sin_moneda(env, monkeypatch):
    """Un 4xx al crear la factura CON moneda fija (p. ej. importe bajo el
    mínimo del par) reintenta SIN moneda: la compra nunca se bloquea por la
    moneda y queda la factura del modo compatible (moneda en la página)."""
    env.settings.nowpayments_pay_currency = "ltc"
    await seed_catalog(env)
    original = env.np.create_invoice

    async def create_invoice_selectivo(**kwargs):
        if kwargs.get("pay_currency"):
            raise NpError("NOWPayments 400 en POST /invoice: PAYMENT_MIN_AMOUNT error", status_code=400)
        return await original(**kwargs)

    env.np.create_invoice = create_invoice_selectivo
    client = await make_client(env, monkeypatch, 683)
    await client.start()
    await _comprar_hasta_factura(client)
    assert "Factura de pago" in client.text()
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id is None  # sin pago pre-creado (modo v1.6.0)
        assert payment.invoice_url
        acciones = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "payment.invoice_currency_fallback" in acciones


async def test_ipn_sigue_funcionando_con_pago_precreado(env):
    """El IPN firmado sigue siendo la vía instantánea: sobre un pago creado
    desde la factura (payment_id conocido), el webhook finished procesa e
    idempotiza igual que antes."""
    env.settings.nowpayments_pay_currency = "ltc"
    order_id, invoice_id = await _pedido_con_factura(env, 684, defer=False)
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        env.np.settle_payment(payment.payment_id, "finished")
    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert result["status"] == "processed"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"


# ---------------------------------------- minería de webhook_events (sin JWT)


async def test_mineria_webhook_events_adopta_el_hermano_finished(env):
    """El cliente reintenta en la página y paga OTRO intento: los IPN
    entregados (webhook_events firmados) contienen AMBOS payment_ids. Sin
    credenciales JWT, «Ya pagué» mina los eventos, adopta el hermano
    «finished» y verifica por GET /v1/payment/{id} — nunca cuenta el pago
    quedado en waiting."""
    env.settings.nowpayments_pay_currency = ""
    env.np.clear_jwt_credentials()
    order_id, invoice_id = await _pedido_con_factura(env, 685)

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


# --------------------------------------------- conciliador sin email/contraseña


async def test_conciliador_sin_jwt_concilia_por_payment_id(env):
    """Con moneda fija y SIN credenciales JWT, el conciliador verifica cada
    pago por GET /v1/payment/{id} (solo API key): concilia el pagado y deja
    el abierto en curso, sin errores de autenticación."""
    env.settings.nowpayments_pay_currency = "ltc"
    env.np.clear_jwt_credentials()
    await seed_catalog(env)
    user = await make_user(env, 686)
    ids: list[tuple[str, str]] = []
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        for _ in range(2):
            order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
            payment = await bundle.payments.create_invoice_for_order(order)
            ids.append((payment.invoice_id, payment.payment_id))
        await session.commit()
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


async def test_conciliador_sin_jwt_ni_pagos_no_falsa_errores(env):
    """Facturas sin payment_id, sin eventos IPN y sin credenciales JWT: NO son
    errores — el conciliador las contabiliza como «sin vía de descubrimiento»
    y continúa (antes: 401 «Authorization header is empty» en cada ciclo)."""
    env.np.clear_jwt_credentials()
    await _pedido_con_factura(env, 687)  # defer=True: sin pago iniciado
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
    auténtico; se verifica contra la API, se exige asociación con la factura
    y el pedido se concilia. Sin nueva factura, sin re-pago, sin editar la
    base de datos a mano y sin email/contraseña."""
    env.np.clear_jwt_credentials()
    order_id, invoice_id = await _pedido_con_factura(env, 688)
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
    env.np.clear_jwt_credentials()
    order_id, _invoice = await _pedido_con_factura(env, 689)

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
    order_id, invoice_id = await _pedido_con_factura(env, 690)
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
    await admin.press("🔍 Pedido")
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
    env.np.clear_jwt_credentials()
    order_id, invoice_id = await _pedido_con_factura(env, 691)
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


async def test_cliente_real_invoice_payment_y_status_solo_api_key(monkeypatch):
    """Garantía HTTP: POST /v1/invoice-payment y GET /v1/payment/{id} se envían
    con x-api-key y SIN cabecera Authorization (nunca se pide JWT)."""
    vistas: list[tuple[str, dict, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        vistas.append((f"{request.method} {request.url.path}",
                       dict(request.headers), {}))
        if request.url.path.endswith("/invoice-payment"):
            assert request.headers.get("x-api-key") == "clave-de-prueba"
            assert "authorization" not in {k.lower() for k in request.headers.keys()}
            body = json.loads(request.content.decode())
            assert body["iid"] == "inv_123"
            assert body["pay_currency"] == "ltc"
            assert "email" not in body and "password" not in body
            return httpx.Response(200, json={
                "payment_id": 556677,
                "invoice_id": 123,
                "payment_status": "waiting",
                "pay_address": "addr-demo",
                "price_amount": 1.0,
                "price_currency": "usd",
                "pay_amount": 0.011,
                "pay_currency": "ltc",
                "order_id": "HJ-1",
            })
        if request.url.path.endswith("/payment/556677"):
            assert request.headers.get("x-api-key") == "clave-de-prueba"
            assert "authorization" not in {k.lower() for k in request.headers.keys()}
            return httpx.Response(200, json={
                "payment_id": 556677,
                "invoice_id": 123,
                "payment_status": "finished",
                "price_amount": 1.0,
                "price_currency": "usd",
                "pay_currency": "ltc",
                "actually_paid": 0.011,
                "order_id": "HJ-1",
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
        pay = await np.create_payment_from_invoice(invoice_id="inv_123", pay_currency="LTC")
        assert pay.payment_id == "556677"
        assert pay.invoice_id == "123"
        estado = await np.get_payment("556677")
        assert estado.effective_status == "finished"
        assert np.has_jwt_credentials is False
    finally:
        await np.aclose()


# ------------------------------------------------------- configuración v1.6.7


def test_config_pay_currency_y_jwt_opcional():
    """La moneda fija elimina la recomendación de arranque; las credenciales
    JWT son OPCIONALES en todos los casos y los diagnósticos no exponen valores."""
    s = build_settings(_env_file=None, nowpayments_api_key="CLAVE-DEMO",
                       nowpayments_pay_currency="ltc")
    msgs = " ".join(s.validate_runtime())
    assert "NOWPAYMENTS_PAY_CURRENCY" not in msgs  # moneda fija → sin recomendación
    s_jwt = build_settings(_env_file=None, nowpayments_api_key="CLAVE-DEMO",
                           nowpayments_auth_email="demo@x.invalid",
                           nowpayments_auth_password="PASS-DEMO")
    assert "NOWPAYMENTS_PAY_CURRENCY" not in " ".join(s_jwt.validate_runtime())
    for config in (s, s_jwt):
        texto = " ".join(config.validate_runtime())
        assert "CLAVE-DEMO" not in texto and "PASS-DEMO" not in texto and "demo@x.invalid" not in texto


@pytest.mark.parametrize("moneda", ["LTC", "  ltc  "])
async def test_moneda_fija_se_normaliza_al_crear_el_pago(env, monkeypatch, moneda):
    """La moneda configurada (mayúsculas/espacios) llega NORMALIZADA al cliente:
    POST /invoice-payment se hace con la moneda en minúsculas y sin espacios."""
    env.settings.nowpayments_pay_currency = moneda
    recibidas: list[str] = []
    original = env.np.create_payment_from_invoice

    async def captura(**kwargs):
        recibidas.append(kwargs["pay_currency"])
        return await original(**kwargs)

    env.np.create_payment_from_invoice = captura
    await _pedido_con_factura(env, 692, defer=False)
    assert recibidas == ["ltc"]
