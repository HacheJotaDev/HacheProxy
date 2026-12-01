"""Regresiones v1.6.9 — notificaciones automáticas NOWPayments (modelo BotUlp).

Mecanismo adaptado a Docker Compose + FastAPI:
- Detección automática de IP pública cuando no hay PUBLIC_BASE_URL.
- Factura alojada v1.6.5 INTACTA (enlace + libre elección de criptomoneda,
  NUNCA pay_currency) con ipn_callback_url individual por factura.
- Solo API Key + IPN Secret; sin dependencia del webhook global del panel.
- Reintento sin callback si NOWPayments rechaza la URL IPN (400/422).
- Recuperación manual de pagos antiguos: intacta.

Todas las pruebas usan respuestas SIMULADAS (mock + IP fija de prueba
TEST-NET): sin cargos ni compras reales.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, Order, Payment, WebhookEvent
from app.integrations.nowpayments import NpError
from app.services.payments import PaymentAuthError, PaymentRequestError, _looks_like_ipn_rejection
from tests.conftest import make_user, seed_catalog

FAKE_IP = "203.0.113.77"  # TEST-NET-3: válida sintácticamente, no enruta


def _sin_dominio_con_ip(env):
    """Convierte el entorno en una VPS SIN dominio con IP pública detectada."""
    env.settings.public_base_url = ""
    env.settings.auto_public_ip = FAKE_IP


async def _factura(env, user):
    """Pedido awaiting_payment + factura alojada dentro de UNA sesión viva.

    Devuelve (order_id, invoice_id). El spy de create_invoice, si el test lo
    instala en env.np, ya está aplicado al entrar aquí.
    """
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        return order.id, payment.invoice_id


# ------------------------------------- callback directo con IP detectada


async def test_factura_con_ip_detectada_lleva_callback_directo(env):
    """Sin PUBLIC_BASE_URL pero con IP pública detectada: la factura nace con
    http://IP:PUERTO/webhook/nowpayments[/token] y NUNCA con pay_currency."""
    await seed_catalog(env)
    user = await make_user(env, 690)
    _sin_dominio_con_ip(env)
    env.np.defer_invoice_payment = True
    visto: dict = {}
    original = env.np.create_invoice

    async def spy(**kwargs):
        visto.update(kwargs)
        return await original(**kwargs)

    env.np.create_invoice = spy
    order_id, invoice_id = await _factura(env, user)

    assert "pay_currency" not in visto  # flujo v1.6.5 intacto: moneda libre
    assert visto["ipn_callback_url"] == (
        f"http://{FAKE_IP}:{env.settings.api_port}/webhook/nowpayments/"
        f"{env.settings.nowpayments_ipn_path_token}"
    )
    assert visto["ipn_callback_url"].startswith("http://")  # callback directo
    async with env.sm() as session:
        payment = (await session.execute(select(Payment).where(Payment.invoice_id == invoice_id))).scalar_one()
        assert payment.invoice_url  # enlace alojado intacto
        acciones = {a.action: a for a in (await session.execute(select(AuditLog))).scalars()}
        assert acciones["payment.invoice_created"].data.get("ipn_callback") is True
        assert "payment.invoice_without_ipn" not in acciones
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"


async def test_ipn_del_callback_directo_completa_el_pedido(env):
    """Extremo a extremo: factura con callback directo → IPN firmado llega por
    esa URL (el servidor FastAPI ya la sirve) → payment_id adjuntado →
    verificación con GET /payment/{id} → pedido pagado. Una sola operación."""
    await seed_catalog(env)
    user = await make_user(env, 691)
    _sin_dominio_con_ip(env)
    env.np.defer_invoice_payment = True
    order_id, invoice_id = await _factura(env, user)

    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")
    async with env.sm() as s2:
        b2 = env.container.bundle(s2)
        result = await b2.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await s2.commit()
    assert result["status"] == "processed"

    async with env.sm() as s3:
        order = await s3.get(Order, order_id)
        assert order.status in ("paid", "completed")  # pagado (y aprovisionado si tocó)
        row = (await s3.execute(select(Payment).where(Payment.invoice_id == invoice_id))).scalar_one()
        assert row.payment_id  # el IPN lo trajo
        ev = (await s3.execute(select(WebhookEvent))).scalars().first()
        assert ev.status == "processed" and ev.signature_valid is True


async def test_sin_dominio_ni_ip_la_factura_nace_sin_callback(env):
    """Reserva v1.6.8 conservada: sin dominio NI IP detectable la factura se
    registra sin callback con auditoría explícita (recuperación manual)."""
    await seed_catalog(env)
    user = await make_user(env, 692)
    env.settings.public_base_url = ""
    env.settings.auto_public_ip = ""
    env.np.defer_invoice_payment = True
    order_id, invoice_id = await _factura(env, user)

    async with env.sm() as session:
        payment = (await session.execute(select(Payment).where(Payment.invoice_id == invoice_id))).scalar_one()
        assert payment.invoice_url  # el cliente SIGUE recibiendo su enlace
        acciones = {a.action: a for a in (await session.execute(select(AuditLog))).scalars()}
        assert "payment.invoice_without_ipn" in acciones
        assert "IP pública detectable" in acciones["payment.invoice_without_ipn"].data["reason"]


# ------------------------------------- reintento sin callback (modelo BotUlp)


def test_detector_de_rechazo_ipn():
    assert _looks_like_ipn_rejection("NOWPayments 400 en POST /invoice: invalid ipn_callback_url")
    assert _looks_like_ipn_rejection("callback url is not allowed")
    assert not _looks_like_ipn_rejection("NOWPayments 400 en POST /invoice: fixed_rate is not allowed")
    assert not _looks_like_ipn_rejection("")


async def test_reintento_sin_callback_cuando_nowpayments_rechaza_la_url(env):
    """HTTP 400 mencionando «ipn» → reintento SIN callback (la factura NO se
    pierde) + auditoría payment.ipn_callback_rejected."""
    await seed_catalog(env)
    user = await make_user(env, 693)
    _sin_dominio_con_ip(env)
    env.np.defer_invoice_payment = True
    llamadas: list[dict] = []
    original = env.np.create_invoice

    async def flaky(**kwargs):
        llamadas.append(kwargs)
        if len(llamadas) == 1:
            raise NpError(
                "NOWPayments 400 en POST /invoice: invalid ipn_callback_url",
                status_code=400,
            )
        return await original(**kwargs)

    env.np.create_invoice = flaky
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        invoice_id = payment.invoice_id

    assert len(llamadas) == 2
    assert llamadas[0]["ipn_callback_url"]  # 1er intento: con callback
    assert llamadas[1]["ipn_callback_url"] is None  # 2º intento: SIN callback
    assert "pay_currency" not in llamadas[0] and "pay_currency" not in llamadas[1]
    async with env.sm() as session:
        row = (await session.execute(select(Payment).where(Payment.invoice_id == invoice_id))).scalar_one()
        assert row.invoice_url
        acciones = {a.action: a for a in (await session.execute(select(AuditLog))).scalars()}
        rechazo = acciones["payment.ipn_callback_rejected"]
        assert rechazo.data["retry_without_callback"] is True


async def test_rechazo_400_ajeno_no_reintenta(env):
    """Un 400 NO relacionado con el IPN (p. ej. fixed_rate) NO dispara el
    reintento: se comporta igual que v1.6.8 (PaymentRequestError)."""
    await seed_catalog(env)
    user = await make_user(env, 694)
    _sin_dominio_con_ip(env)
    env.np.defer_invoice_payment = True
    llamadas: list[dict] = []

    async def always_400(**kwargs):
        llamadas.append(kwargs)
        raise NpError(
            "NOWPayments 400 en POST /invoice: fixed_rate is not allowed",
            status_code=400,
        )

    env.np.create_invoice = always_400
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        with pytest.raises(PaymentRequestError):
            await bundle.payments.create_invoice_for_order(order)
    assert len(llamadas) == 1  # sin reintento


async def test_rechazo_auth_401_no_reintenta(env):
    """Un 401 (desajuste clave↔entorno) NO dispara el reintento: sube como
    PaymentAuthError con diagnóstico de entorno, igual que v1.6.8."""
    await seed_catalog(env)
    user = await make_user(env, 695)
    _sin_dominio_con_ip(env)
    env.np.defer_invoice_payment = True
    llamadas: list[dict] = []

    async def always_401(**kwargs):
        llamadas.append(kwargs)
        raise NpError("NOWPayments 401: Invalid api key", status_code=401)

    env.np.create_invoice = always_401
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        with pytest.raises(PaymentAuthError):
            await bundle.payments.create_invoice_for_order(order)
    assert len(llamadas) == 1


# ------------------------------------- lo conservado (requisito del titular)


async def test_con_dominio_el_callback_sigue_siendo_el_del_dominio(env):
    """Con PUBLIC_BASE_URL la prioridad es el dominio (Nginx existente), no la
    IP detectada — reutiliza la configuración Nginx cuando corresponda."""
    await seed_catalog(env)
    user = await make_user(env, 696)
    env.settings.public_base_url = "https://bot.example.com"
    env.settings.auto_public_ip = FAKE_IP  # detectada PERO hay dominio
    env.np.defer_invoice_payment = True
    visto: dict = {}
    original = env.np.create_invoice

    async def spy(**kwargs):
        visto.update(kwargs)
        return await original(**kwargs)

    env.np.create_invoice = spy
    await _factura(env, user)

    assert visto["ipn_callback_url"].startswith("https://bot.example.com")
    assert FAKE_IP not in visto["ipn_callback_url"]


async def test_recuperacion_manual_sigue_funcionando(env):
    """La recuperación manual de pagos antiguos (payment_id del panel) queda
    intacta en v1.6.9."""
    await seed_catalog(env)
    admin = await make_user(env, 900, role="admin")
    _sin_dominio_con_ip(env)
    env.np.defer_invoice_payment = True
    order_id, invoice_id = await _factura(env, admin)

    # payment_id que el admin copia del panel de NOWPayments
    payload, _sig = env.np.build_ipn_payload(invoice_id, "waiting")
    pid = str(payload["payment_id"])
    async with env.sm() as s2:
        b2 = env.container.bundle(s2)
        order = await s2.get(Order, order_id)
        result = await b2.payments.recover_order_payment(order, pid, actor_id=900)
        await s2.commit()
    assert result["ok"] is True
