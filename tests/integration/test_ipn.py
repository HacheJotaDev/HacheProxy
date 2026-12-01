"""Pruebas de IPN: firmas, duplicados, parciales, vencidos y reembolsos."""

import json

import pytest
from sqlalchemy import select

from app.db.models import LedgerEntry, Order, Payment, WebhookEvent


@pytest.mark.asyncio
async def test_invalid_signature_rejected(env):
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 300)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        order_id = order.id
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id

    payload, _sig = env.np.build_ipn_payload(invoice_id, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), "firma-falsa")
        await session.commit()
    assert result["status"] == "rejected"

    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"
        event = (await session.execute(select(WebhookEvent))).scalar_one()
        assert event.signature_valid is False
        assert event.status == "ignored"


@pytest.mark.asyncio
async def test_unknown_invoice_ignored(env):
    payload = {"invoice_id": "desconocida", "payment_status": "finished", "price_amount": 10.0}
    from app.integrations.nowpayments.ipn import compute_ipn_signature

    sig = compute_ipn_signature(payload, "test-ipn-secret")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert result["status"] == "ignored"


@pytest.mark.asyncio
async def test_duplicate_webhook_is_noop(env):
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 310)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id

    env.np.set_status(invoice_id, "finished")
    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")
    body = json.dumps(payload).encode()

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        r1 = await bundle.payments.handle_ipn(body, sig)
        await session.commit()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        r2 = await bundle.payments.handle_ipn(body, sig)  # mismo cuerpo exacto
        await session.commit()
    assert r1["status"] == "processed"
    assert r2["status"] == "duplicate"

    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        print("REVIEW_REASON_DEBUG:", order.review_reason, "| NOTIFIER:", env.notifier.admin_messages)
        assert order.status == "completed"
        revenue_entries = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        assert len(revenue_entries) == 1  # no se duplica el ingreso


@pytest.mark.asyncio
async def test_partial_payment_goes_to_review(env):
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 320)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id
        expected = payment.price_amount_usd_cents

    # Mock: 5 GB → 2.00 USD esperado; pagamos la mitad en cripto (actually_paid=1)
    # v1.6.6: un parcial PENDIENTE es «partially_paid» (estado oficial de
    # NOWPayments para «se recibió menos, decisión del comercio pendiente»).
    # «finished» significa factura CERRADA (parcial ACEPTADO): ese flujo se
    # prueba en test_v166_regressions.py (reconciliación del parcial aceptado).
    env.np.set_status(invoice_id, "partially_paid", actually_paid=1.0)
    payload, sig = env.np.build_ipn_payload(invoice_id, "partially_paid", actually_paid=1.0)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        outcome = await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert outcome["status"] == "processed"

    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "review"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.payment_status == "partially_paid"
        assert payment.is_final is True
        assert payment.received_usd_cents is not None
        assert payment.received_usd_cents < expected
        assert any("PAGO PARCIAL" in m for m in env.notifier.admin_messages)
        # El proveedor no recibe nada
        assert env.hp.balance_cents == 50_000


@pytest.mark.asyncio
async def test_expired_payment_cancels_order(env):
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 330)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id
        order_id = order.id

    payload, sig = env.np.build_ipn_payload(invoice_id, "expired")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "cancelled"
        payment = (await session.execute(select(Payment))).scalar_one()
        assert payment.is_final is True


@pytest.mark.asyncio
async def test_refund_records_ledger_entry(env):
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    user = await make_user(env, 340)
    invoice_id, _ = await make_paid_order(env, user, quantity=5, enable_live=True)

    payload, sig = env.np.build_ipn_payload(invoice_id, "refunded")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    async with env.sm() as session:
        refunds = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "refund")
        )).scalars().all()
        assert len(refunds) == 1
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"  # el pedido ya estaba completado; se registra la devolución


@pytest.mark.asyncio
async def test_manual_check_uses_official_api(env):
    """El botón «Verificar» consulta la API oficial (no se fía del propio botón)."""
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 350)
    # v1.6.0: la página alojada real no crea el pago hasta que el cliente
    # elige la criptomoneda en ella — el mock lo modela con este flag.
    env.np.defer_invoice_payment = True
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        order_id = order.id
        payment = (await session.execute(select(Payment))).scalar_one()

    # v1.6.0: mientras el cliente no elija moneda en la página de la factura
    # (ni llegue el primer IPN), no hay payment_id ni pago consultable por
    # GET /payment/?invoiceId=…
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        outcome = await bundle.payments.check_order_payment(order)
        await session.commit()
    assert outcome == "sin_payment_id"
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"

    # El cliente elige moneda en la página: primer IPN (waiting) con payment_id
    payload, signature = env.np.build_ipn_payload(payment.invoice_id, "waiting")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(json.dumps(payload).encode(), signature)
        await session.commit()
    assert result["status"] == "processed"

    # El usuario pulsa el botón PERO aún no pagó: la consulta oficial (GET
    # /payment/{id}) responde waiting y el pedido sigue esperando pago
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        outcome = await bundle.payments.check_order_payment(order)
        await session.commit()
    assert outcome in {"in_progress", "waiting"}
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "awaiting_payment"

    # Ahora paga de verdad (la red confirma) y vuelve a pulsar
    env.np.set_status(payment.invoice_id, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        outcome = await bundle.payments.check_order_payment(order)
        await session.commit()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"
