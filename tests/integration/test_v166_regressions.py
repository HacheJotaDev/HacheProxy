"""Regresiones v1.6.6 — corrección crítica de NOWPayments y conciliación real.

Incidente real (producción, primera compra):
- Producto Residential Lite × 1 GB · $1.00 · pago LTC.
- Solicitado 0.02283519 LTC; recibido 0.02273519 LTC (0.0001 LTC de comisión
  de Binance); salida NOWPayments 0.97212 USDT.
- Estado real en NOWPayments: partially_paid → finished (parcial ACEPTADO
  manualmente desde el panel del comercio).
- HacheProxy seguía mostrando «Todavía no consta actividad de pago» porque:
  BUG-01 el descubrimiento dependía del listado GET /v1/payment/ (exige Bearer
  JWT del panel — credenciales que la tienda NUNCA almacenó); BUG-03 el fallo
  se presentaba al cliente como «sin actividad»; BUG-04 un finished tras un
  parcial nunca reconciliaba.

v1.6.8 (adaptación de los casos): la arquitectura es modelo BotUlp — solo
API Key + IPN Secret, moneda elegida por el cliente en la página, payment_id
entregado por el IPN firmado y descubierto por minería de webhook_events.
Estas pruebas cubren los 16 casos obligatorios con respuestas SIMULADAS
(mock + httpx.MockTransport). Sin cargos ni compras reales.

Convención de estado adoptada (semántica oficial de NOWPayments):
- «partially_paid» = parcial PENDIENTE (decisión del comercio sin tomar) → revisión.
- «finished»       = factura CERRADA (el comercio ACEPTÓ el pago, total o parcial)
  → se reconcilia con la política existente.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import build_settings
from app.db.models import AuditLog, LedgerEntry, Order, Payment, WebhookEvent
from app.integrations.nowpayments import NpAuthError, NpError
from app.services.scheduler import Reconciler
from tests.conftest import make_user, seed_catalog
from tests.integration.tg_client import make_client

MSG_SIN_ACTIVIDAD = "Todavía no consta actividad de pago"
MSG_NO_VERIFICADO = "No pudimos verificar tu pago en este momento"


async def _crear_pedido_con_factura(env, telegram_id: int, *, defer: bool = True):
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


async def _adjuntar_por_ipn(env, invoice_id: str) -> str:
    """Simula el callback firmado «waiting» de la página: el cliente eligió
    moneda y NOWPayments creó el pago; el IPN entrega el payment_id (v1.6.8)."""
    pid = env.np.choose_currency_on_page(invoice_id, "ltc")
    payload, sig = env.np.ipn_payload_for_payment(pid, "waiting")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    return pid


async def _pulsar_ver_estado(client):
    """Recorre el bot hasta pulsar «Ver estado · <número>» del pedido."""
    await client.start()
    await client.press("Mis pedidos")
    objetivo = next(b for b in client.buttons() if "Ver estado" in b.get("text", ""))
    await client.press(objetivo["text"])


# ------------------------------------------------ BUG-01: 401 al verificar (v1.6.8)


async def test_401_al_verificar_cliente_ve_advertencia_no_sin_actividad(env, monkeypatch):
    """Caso 2 (adaptado v1.6.8) — la API rechaza la verificación (401, p. ej.
    clave de otro entorno): el botón «Ya pagué» muestra la advertencia de
    verificación fallida, JAMÁS «sin actividad»."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 660)
    pid = await _adjuntar_por_ipn(env, invoice_id)  # payment_id ya conocido

    async def sin_api_key(payment_id: str):
        raise NpAuthError(
            "NOWPayments 401 en GET /payment/pay: Authorization header is empty",
            status_code=401,
        )

    env.np.get_payment = sin_api_key
    client = await make_client(env, monkeypatch, 660)
    await _pulsar_ver_estado(client)
    text = client.text()
    assert MSG_NO_VERIFICADO in text
    assert "no vuelvas a pagar" in text
    assert MSG_SIN_ACTIVIDAD not in text
    # el pedido NO cambia de estado por un fallo de consulta
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"


async def test_config_produccion_exige_dominio_e_ipn_secret():
    """Caso 5 (adaptado v1.6.8) — en producción, los avisos de arranque
    señalan lo que habilita la detección: PUBLIC_BASE_URL (callback IPN) y
    NOWPAYMENTS_IPN_SECRET (firma). NUNCA piden credenciales del panel ni
    recomiendan fijar moneda, y no exponen valores."""
    s = build_settings(_env_file=None, app_env="production",
                       nowpayments_api_key="CLAVE-DEMO",
                       nowpayments_ipn_secret="SECRETO-DEMO")
    msgs = " ".join(s.validate_runtime())
    assert "PUBLIC_BASE_URL vacío" in msgs  # sin dominio no hay callback IPN
    assert "NOWPAYMENTS_PAY_CURRENCY" not in msgs
    assert "NOWPAYMENTS_AUTH_EMAIL" not in msgs
    s2 = build_settings(_env_file=None, app_env="production",
                        nowpayments_api_key="CLAVE-DEMO",
                        nowpayments_sandbox=False,
                        public_base_url="https://bot.example.com")
    msgs2 = " ".join(s2.validate_runtime())
    assert "IPN secret" in msgs2  # producción sin IPN secret: notificaciones no verificables
    for texto in (msgs, msgs2):
        assert "CLAVE-DEMO" not in texto and "SECRETO-DEMO" not in texto


# ------------------------------------------------ BUG-03: botón «Ya pagué»


async def test_boton_ya_pague_429_y_errores_temporales(env, monkeypatch):
    """Caso 11 (y 6) — HTTP 429 y errores temporales del proveedor: el cliente
    ve la advertencia honesta; el pedido queda intacto y no se cancela."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 661)
    await _adjuntar_por_ipn(env, invoice_id)

    async def saturado(payment_id: str):
        raise NpError("NOWPayments 429 en GET /payment/pay: Too many requests", status_code=429)

    env.np.get_payment = saturado
    client = await make_client(env, monkeypatch, 661)
    await _pulsar_ver_estado(client)
    assert MSG_NO_VERIFICADO in client.text()
    assert MSG_SIN_ACTIVIDAD not in client.text()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"


async def test_boton_ya_pague_sin_actividad_legitima(env, monkeypatch):
    """Caso 7 — factura sin actividad de pago (consulta EXITOSA y vacía): ahí
    SÍ corresponde el mensaje «todavía no consta actividad de pago»."""
    order_id, _invoice = await _crear_pedido_con_factura(env, 662)  # sin elegir moneda
    client = await make_client(env, monkeypatch, 662)
    await _pulsar_ver_estado(client)
    assert MSG_SIN_ACTIVIDAD in client.text()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"


async def test_boton_ya_pague_con_pago_descubierto_completa(env, monkeypatch):
    """Complemento del caso 11 — tras el IPN que entrega el payment_id y el
    pago finished en la pasarela, el botón verifica con GET /payment/{id}
    (solo API key) y completa el pedido."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 663)
    pid = await _adjuntar_por_ipn(env, invoice_id)
    env.np.settle_payment(pid, "finished")
    client = await make_client(env, monkeypatch, 663)
    await _pulsar_ver_estado(client)
    assert "Pago verificado" in client.text()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id == pid
        assert payment.payment_status == "finished"


# ------------------------------------------------ BUG-02: asociación de pagos


def _evento_ipn(invoice_id: str, pid: str, status: str, order_id: str) -> WebhookEvent:
    """Evento IPN registrado con firma válida (como lo deja handle_ipn)."""
    return WebhookEvent(
        source="nowpayments", event_type=status,
        external_id=invoice_id, dedup_key=f"reg-{pid}-{status}",
        signature_valid=True, status="ignored", error="unknown_payment",
        payload={"invoice_id": invoice_id, "payment_id": pid,
                 "payment_status": status, "pay_currency": "ltc",
                 "order_id": order_id},
    )


async def test_factura_con_multiples_pagos_elige_el_decisivo(env, monkeypatch):
    """Caso 8 — varios pagos asociados a la factura (reintentos del cliente en
    la página): NO se toma «el primero» a ciegas; la minería valida la
    asociación (invoice_id/order_id) y adopta el más decisivo (finished),
    auditando todos los candidatos en raw_payload."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 664)
    p1 = env.np.choose_currency_on_page(invoice_id, "ltc")
    env.np.settle_payment(p1, "expired")                # 1er intento: expiró
    p2 = env.np.add_invoice_payment(invoice_id, "finished", currency="ltc",
                                    actually_paid=0.9)  # 2º intento: pagado
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        session.add(_evento_ipn(invoice_id, p1, "expired", order.number))
        session.add(_evento_ipn(invoice_id, p2, "finished", order.number))
        await session.commit()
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
        # auditoría del descubrimiento: TODOS los candidatos quedan registrados
        descubiertos = {d["payment_id"] for d in payment.raw_payload["discovered_payments"]}
        assert descubiertos == {p1, p2}
        # un solo resultado financiero
        revenues = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        assert len(revenues) == 1


async def test_pagos_ajenos_a_la_factura_no_se_contabilizan(env, monkeypatch):
    """Caso 8 (validación) — un evento IPN con order_id de OTRO pedido no se
    adopta aunque llegue firmado: no se contabilizan pagos ajenos."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 665)
    p_ajeno = env.np.add_invoice_payment(invoice_id, "finished", currency="ltc")
    # el pago ajeno apunta a OTRO pedido (como una transacción de otro proyecto)
    env.np._payments[p_ajeno]["order_id"] = "HJ-OTRO-PEDIDO-999"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        session.add(_evento_ipn(invoice_id, p_ajeno, "finished", "HJ-OTRO-PEDIDO-999"))
        await session.commit()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        outcome = await bundle.payments.check_order_payment(order)
        await session.commit()
    assert outcome == "sin_payment_id"  # consulta exitosa; nada asociable a ESTE pedido
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_id is None
        assert payment.raw_payload.get("excluded_payments")


# ------------------------------------------------ BUG-04: parcial → finished


async def test_pago_parcial_pendiente_pasa_a_revision(env, monkeypatch):
    """Caso 9 — parcial PENDIENTE (partially_paid): revisión humana, sin entrega,
    exactamente la política existente."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 666)
    env.np.choose_currency_on_page(invoice_id, "ltc")
    payload, sig = env.np.build_ipn_payload(invoice_id, "partially_paid", actually_paid=0.5)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert result["status"] == "processed"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "review"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "partially_paid"
        assert payment.is_final is True
        assert env.hp.balance_cents == 50_000  # nada se aprovisionó


async def test_parcial_aceptado_reconcilia_como_finished(env, monkeypatch):
    """Caso 10 — parcial ACEPTADO manualmente en el panel (partially_paid →
    finished, la transición real del incidente): el pedido se reconcilia con
    la política existente (paid → aprovisionamiento), con auditoría del
    faltante y alerta al admin. Sin nueva factura, sin tocar la base a mano."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 667)
    pid = env.np.choose_currency_on_page(invoice_id, "ltc")
    # 1) parcial pendiente (IPN): pedido a revisión
    payload, sig = env.np.build_ipn_payload(invoice_id, "partially_paid", actually_paid=0.5)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    # 2) el comercio ACEPTA el parcial en el panel: NOWPayments cierra finished
    env.np.set_status(invoice_id, "finished", actually_paid=0.5)
    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    assert report["payments"]["partial_rechecked"] >= 1
    assert report["payments"]["paid"] >= 1
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "finished"
        assert payment.payment_id == pid
        # auditoría de la aceptación del parcial
        actions = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "payment.partial_accepted" in actions
        # un solo ingreso
        revenues = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        assert len(revenues) == 1
    # alerta al admin por el faltante aceptado
    assert any("parcial aceptado" in m.lower() for m in env.notifier.admin_messages)


# ------------------------------------------------ BUG-05: IPN


async def test_webhook_duplicado_es_idempotente(env, monkeypatch):
    """Caso 12 — webhook duplicado (mismo cuerpo): el segundo es un no-op."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 668)
    env.np.choose_currency_on_page(invoice_id, "ltc")
    env.np.set_status(invoice_id, "finished")
    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")
    raw = json.dumps(payload).encode()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        r1 = await bundle.payments.handle_ipn(raw, sig)
        await session.commit()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        r2 = await bundle.payments.handle_ipn(raw, sig)
        await session.commit()
    assert r1["status"] == "processed"
    assert r2["status"] == "duplicate"
    async with env.sm() as session:
        revenues = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        assert len(revenues) == 1
        events = (await session.execute(select(WebhookEvent))).scalars().all()
        assert len(events) == 1  # el duplicado no se re-registra


async def test_webhook_fuera_de_orden_no_rebobina(env, monkeypatch):
    """Caso 13 — webhook recibido FUERA de orden (waiting tardío tras finished):
    el estado del pago y del pedido NO retroceden."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 669)
    env.np.choose_currency_on_page(invoice_id, "ltc")
    env.np.set_status(invoice_id, "finished")
    payload_fin, sig_fin = env.np.build_ipn_payload(invoice_id, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload_fin).encode(), sig_fin)
        await session.commit()
    # evento VIEJO que llega tarde: waiting con cuerpo distinto (no dedup)
    env.np.set_status(invoice_id, "waiting")
    payload_wait, sig_wait = env.np.build_ipn_payload(invoice_id, "waiting")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload_wait).encode(), sig_wait)
        await session.commit()
    assert result["status"] == "processed"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"  # no retrocede
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "finished"  # no rebobina a waiting


async def test_ipn_firmado_siempre_verifica_contra_la_api(env, monkeypatch):
    """BUG-05 — el IPN «finished» se re-verifica con GET /payment/{id} antes de
    aceptar: si la API no confirma, el evento queda registrado para revisión
    (event.status=failed) y el pedido NO se marca pagado (recuperable por el
    conciliador)."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 670)
    env.np.choose_currency_on_page(invoice_id, "ltc")
    env.np.set_status(invoice_id, "finished")
    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")

    async def verify_rota(payment_id: str):
        raise NpError("NOWPayments 503 en GET /payment/pay: error interno", status_code=503)

    env.np.get_payment = verify_rota
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert result["status"] == "error"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"
        events = (await session.execute(select(WebhookEvent))).scalars().all()
        assert events and events[-1].status == "failed"


# ------------------------------------------------ BUG-06: conciliador


async def test_conciliador_aisla_el_fallo_de_un_pedido(env, monkeypatch):
    """Caso 6 — un fallo de autenticación/pasarela en UN pago no interrumpe la
    conciliación de los demás (aislamiento por pedido + diagnóstico por clase)."""
    await seed_catalog(env)
    user = await make_user(env, 671)
    env.np.defer_invoice_payment = True
    ids: list[str] = []
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        for _ in range(2):
            order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
            payment = await bundle.payments.create_invoice_for_order(order)
            ids.append(payment.invoice_id)
        await session.commit()

    # IPN «waiting» por factura: los payment_id quedan conocidos (v1.6.8)
    pids = {iid: await _adjuntar_por_ipn(env, iid) for iid in ids}
    env.np.settle_payment(pids[ids[1]], "finished")

    get_payment_original = env.np.get_payment
    falla = {pids[ids[0]]}  # el 1er pedido falla; el 2º paga

    async def get_selectivo(payment_id: str):
        if payment_id in falla:
            raise NpAuthError(
                "NOWPayments 401 en GET /payment/pay: Authorization header is empty",
                status_code=401,
            )
        return await get_payment_original(payment_id)

    env.np.get_payment = get_selectivo
    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    stats = report["payments"]
    assert stats["errors"] == 1
    assert stats["paid"] == 1
    assert stats["error_kinds"] == {"auth": 1}
    # el pedido SIN fallo sí quedó pagado y completado
    async with env.sm() as session:
        pagos = (await session.execute(select(Payment).order_by(Payment.id))).scalars().all()
        estados = {p.invoice_id: p.payment_status for p in pagos}
        assert estados[ids[0]] in (None, "waiting")  # el fallido sigue abierto/sin verificar
        assert estados[ids[1]] == "finished"  # el bueno concilió
        orders = (await session.execute(select(Order).order_by(Order.id))).scalars().all()
        assert orders[1].status == "completed"


async def test_recuperacion_pedido_anterior_a_la_actualizacion(env, monkeypatch):
    """Caso 14 — pedidos pendientes creados ANTES de la actualización: un pago
    real ya «finished» en NOWPayments (parcial aceptado) se concilia por
    consulta auténtica. Sin nueva factura, sin UPDATE manual, sin re-pago."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 672)
    pid = await _adjuntar_por_ipn(env, invoice_id)
    env.np.settle_payment(pid, "finished")
    # Estado PRE-upgrade: payment marcado parcial y FINAL (bloqueado por el
    # bug), con 3 días de antigüedad (fuera de la ventana de 48 h) y pedido en
    # revisión — tal como quedó el pedido real del incidente.
    async with env.sm() as session:
        payment = (await session.execute(select(Payment))).scalar_one()
        payment.is_final = True
        payment.payment_status = "partially_paid"
        payment.created_at = datetime.now(timezone.utc) - timedelta(days=3)
        order = await session.get(Order, order_id)
        order.status = "review"
        order.review_reason = "Pago parcial: requiere decisión."
        await session.commit()

    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    assert report["payments"]["partial_rechecked"] >= 1
    assert report["payments"]["paid"] >= 1
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "finished"
        assert payment.invoice_id == invoice_id  # la MISMA factura: sin re-facturar
        assert payment.payment_id == pid
        payments_count = len((await session.execute(select(Payment))).scalars().all())
        assert payments_count == 1  # no se generó factura nueva


async def test_verificaciones_simultaneas_sin_duplicar_operaciones(env, monkeypatch):
    """Caso 15 — Telegram («Ya pagué»), IPN y conciliador compiten por el mismo
    pedido: un único resultado financiero (idempotencia)."""
    order_id, invoice_id = await _crear_pedido_con_factura(env, 673)
    pid = await _adjuntar_por_ipn(env, invoice_id)
    env.np.settle_payment(pid, "finished")

    # 1) conciliador gana la transición
    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    assert report["payments"]["paid"] >= 1
    # 2) IPN del mismo evento, después
    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        r_ipn = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    # 3) el cliente pulsa «Ya pagué» al final
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        r_btn = await bundle.payments.check_order_payment(order)
        await session.commit()
    assert r_ipn["status"] in {"processed", "duplicate"}
    assert r_btn in {"paid", "already_final", "finished", "ok", "in_progress", "stale_event"}
    async with env.sm() as session:
        revenues = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        assert len(revenues) == 1
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1
        order = await session.get(Order, order_id)
        assert order.status == "completed"


# ------------------------------------------------ seguridad de secretos


async def test_sin_secretos_en_diagnosticos_de_configuracion():
    """Caso 16 — ausencia de secretos en mensajes/diagnósticos: el aviso de
    configuración nunca imprime valores (solo nombres de variables)."""
    s = build_settings(_env_file=None, nowpayments_api_key="CLAVE-DEMO-123",
                       nowpayments_ipn_secret="SECRETO-DEMO-456")
    msgs = " ".join(s.validate_runtime())
    assert "CLAVE-DEMO-123" not in msgs
    assert "SECRETO-DEMO-456" not in msgs
