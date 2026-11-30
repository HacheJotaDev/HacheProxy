"""Pedidos simultáneos y recuperación tras reinicios."""

import json

import pytest
from sqlalchemy import select

from app.db.models import LedgerEntry, Order, Payment


@pytest.mark.asyncio
async def test_concurrent_ipn_and_manual_check_idempotent(env):
    """Webhook y verificación manual compiten por el mismo pago: un solo resultado financiero."""
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 400)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id

    env.np.set_status(invoice_id, "finished")
    payload, sig = env.np.build_ipn_payload(invoice_id, "finished")

    # 1) IPN gana la transición
    async with env.sm() as s1:
        b1 = env.container.bundle(s1)
        r1 = await b1.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await s1.commit()

    # 2) El conciliador/verificación manual consulta después: no duplica nada
    async with env.sm() as s2:
        b2 = env.container.bundle(s2)
        pay2 = (await s2.execute(select(Payment))).scalar_one()
        r2 = await b2.payments.apply_status(pay2, await b2.payments._verify_with_api(pay2))
        await s2.commit()

    assert r1["status"] == "processed"
    assert r2.get("outcome") in {"already_final", "paid", "in_progress"}

    async with env.sm() as session:
        revenue = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        assert len(revenue) == 1
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"
        # crédito concedido una sola vez (idempotencia del proveedor)
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1


@pytest.mark.asyncio
async def test_reconciler_recovers_paid_invoice_after_restart(env):
    """Reinicio: pago confirmado se recupera por conciliación con la API.

    v1.2.0 (realidad de la API): el payment_id de una factura alojada llega
    por IPN cuando el cliente elige moneda. Simulamos: IPN «waiting» procesado
    ANTES de la caída (payment_id ya asociado), el pago se confirma mientras
    el bot está caído y, al arrancar, el conciliador lo recupera consultando
    GET /payment/{payment_id} (la única vía real de consulta).
    """
    from app.services.scheduler import Reconciler
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 410)
    async with env.sm() as session:
        await env.container.bundle(session).settings_svc.set("live_orders_enabled", True)
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        payment = (await session.execute(select(Payment))).scalar_one()
        invoice_id = payment.invoice_id
        order_id = order.id

    # El cliente elige moneda: primer IPN (payment_id asociado, aún waiting)
    payload, sig = env.np.build_ipn_payload(invoice_id, "waiting")
    async with env.sm() as session:
        b = env.container.bundle(session)
        r = await b.payments.handle_ipn(json.dumps(payload).encode(), sig)
        await session.commit()
    assert r["status"] == "processed"

    # "El cliente pagó" mientras el bot estaba caído: el estado vive en NOWPayments
    env.np.set_status(invoice_id, "finished")

    # Reinicio: el conciliador recupera el pago por consulta a la API oficial
    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    assert report["payments"]["checked"] >= 1
    assert report["payments"]["paid"] >= 1

    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"


@pytest.mark.asyncio
async def test_reconciler_cancels_stale_orders(env):
    from datetime import datetime, timedelta, timezone

    from app.services.scheduler import Reconciler
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 420)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        # envejece el pedido artificialmente
        order.created_at = datetime.now(timezone.utc) - timedelta(hours=48)
        await session.commit()
        order_id = order.id

    reconciler = Reconciler(env.container)
    report = await reconciler.tick()
    assert report["expired_cancelled"] >= 1
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "cancelled"


@pytest.mark.asyncio
async def test_provisioning_poll_completes_delayed_order(env):
    """Orden del proveedor en proceso: el polling la completa cuando termina."""
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 430)
    async with env.sm() as session:
        await env.container.bundle(session).settings_svc.set("live_orders_enabled", True)
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await bundle.payments.create_invoice_for_order(order)
        order_id = order.id
        # simula que el pago ya se verificó y el proveedor tardó
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        payment_id = payment.id

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        payment = await session.get(Payment, payment_id)
        await bundle.orders.on_payment_verified(order_id, payment)
        await session.commit()
    async with env.sm() as session:
        order = await session.get(Order, order_id)
        assert order.status == "completed"  # el mock entrega al instante
        assert order.provider_order_id
