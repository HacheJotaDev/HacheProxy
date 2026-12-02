"""Fallos del proveedor: resultado incierto, saldo insuficiente y reintentos seguros."""

import pytest
from sqlalchemy import select

from app.db.models import LedgerEntry, Order, Payment, ProviderTransaction


@pytest.mark.asyncio
async def test_provider_failure_goes_to_review_no_blind_retry(env):
    """Fallos persistentes del proveedor → revisión tras el reintento único.

    v1.6.10 (BUG-05/BUG-07): un 5xx es un resultado INCIERTo — se reintent
    UNA vez inmediata con la MISMA Idempotency-Key (convergencia oficial).
    Si vuelve a fallar, revisión: sin claves nuevas, sin compras a ciegas.
    """
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    env.hp.fail_order_attempts = 5  # fallo persistente: también el reintento único falla
    user = await make_user(env, 500)
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)
    assert outcome["status"] == "processed"

    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "review"
        assert "aprovisionamiento" in (order.review_reason or "").lower()
        # El dinero del cliente no se pierde: el crédito quedó abonado y hay alerta
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1
        # Nada se compró a ciegas: ninguna orden remota ni clave nueva.
        assert len(env.hp._orders) == 0
        assert any("error de aprovisionamiento" in m.lower() for m in env.notifier.admin_messages)


@pytest.mark.asyncio
async def test_transient_500_recovers_with_same_idempotency_key(env):
    """Un 5xx TRANSITORIO se recupera solo: reintento único con la misma
    Idempotency-Key converge y el aprovisionamiento continúa (BUG-05).
    """
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    env.hp.fail_order_attempts = 1  # un solo fallo: el reintento único entra
    user = await make_user(env, 501)
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)
    assert outcome["status"] == "processed"

    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"
        assert order.provider_order_id
        # Una única intención comercial: una sola orden remota.
        assert len(env.hp._orders) == 1


@pytest.mark.asyncio
async def test_uncertain_outcome_retry_uses_same_idempotency_key(env):
    """Resultado incierto (timeout con orden ya creada) → el reintento único
    con la MISMA Idempotency-Key CONVERGE a la orden remota existente.

    v1.6.10: el pedido continúa desde la etapa pendiente (provisioning,
    provider_order_id persistido) y el conciliador la completa con polling;
    el asiento de coste usa el yourCostCents verificado (200 = 40c×5),
    jamás el amountCents comercial (BUG-04).
    """
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    env.hp.fail_uncertain = True
    user = await make_user(env, 510)
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)
    assert outcome["status"] == "processed"

    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        # La respuesta se perdió, pero el reintento único con la MISMA clave
        # converge a la orden ya creada: provisioning continúa.
        assert order.status == "provisioning"
        key_used = list(env.hp._idempotency_seen.keys())
        assert key_used == [order.idempotency_key]
        # La orden SÍ se creó en el proveedor (resultado incierto): una sola.
        assert len(env.hp._orders) == 1
        provider_order_id = next(iter(env.hp._orders.keys()))
        assert order.provider_order_id == provider_order_id
        # el cobro al balance aún no ocurrió (la orden del proveedor sigue en proceso)
        assert env.hp.balance_cents == 50_000

    # El proveedor termina la orden → el polling la completa
    env.hp._orders[provider_order_id]["status"] = "completed"
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = (await session.execute(select(Order))).scalar_one()
        await bundle.orders.poll_provider_order(order)
        await session.commit()
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"
        assert order.provider_order_id == provider_order_id
        assert order.provider_cost_cents == 200  # yourCostCents verificado
        # Un solo cargo al costo en el libro contable — por el COSTE real
        from app.db.models import LedgerEntry

        cost_entries = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "cost")
        )).scalars().all()
        assert len(cost_entries) == 1 and cost_entries[0].debit_cents == 200


@pytest.mark.asyncio
async def test_insufficient_provider_balance(env):
    """v1.3.1: saldo agotado → sin factura ANTES de cobrar nada.

    Y si se agota DESPUÉS de emitir la factura (consumido entre medias), la
    red de seguridad del aprovisionamiento sigue intacta: el 402 manda el
    pedido a revisión con alerta al admin, sin perder dinero del cliente.
    """
    import json

    from app.services.payments import ProviderBalanceError
    from tests.conftest import make_user, seed_catalog

    await seed_catalog(env)
    user = await make_user(env, 520)

    # 1) Saldo agotado ya al facturar: no se genera factura alguna.
    env.hp.balance_cents = 0
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        blocked, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await session.commit()
        blocked_id = blocked.id
        with pytest.raises(ProviderBalanceError):
            await bundle.payments.create_invoice_for_order(blocked)
        await session.rollback()

    # 2) Factura emitida con saldo suficiente y agotado después: 402 → revisión.
    env.hp.balance_cents = 50_000
    env.notifier.admin_messages.clear()
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        paid, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(paid)
        await session.commit()
        invoice_id = payment.invoice_id
        paid_id = paid.id

    env.hp.balance_cents = 0  # consumido entre medias, sin pasar por la facturación
    payload, signature = env.np.build_ipn_payload(invoice_id, "finished")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        outcome = await bundle.payments.handle_ipn(json.dumps(payload).encode(), signature)
        await session.commit()
    assert outcome["status"] == "processed"

    async with env.sm() as session:
        # El pedido bloqueado en facturación no llegó a cobrarse nunca.
        pay_rows = (
            await session.execute(select(Payment).where(Payment.order_id == blocked_id))
        ).scalars().all()
        assert pay_rows == []
        order = await session.get(Order, paid_id)
        assert order.status == "review"
        assert "CAPACIDAD OPERATIVA INSUFICIENTE" in (order.review_reason or "").upper()
        assert any("STOCK OPERATIVO INSUFICIENTE" in m.upper() for m in env.notifier.admin_messages)


@pytest.mark.asyncio
async def test_price_drift_stops_provisioning(env):
    """El costo del proveedor subió tras la cotización → revisión, sin compra."""
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    user = await make_user(env, 530)
    # Sube el costo un 50% justo antes de aprovisionar (después del pago)
    env.hp.cost_multiplier = 1.5
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)

    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "review"
        assert "rentabilidad" in (order.review_reason or "").lower()
        assert env.hp.balance_cents == 50_000  # no se compró nada
        assert any("cambio de precio" in m.lower() for m in env.notifier.admin_messages)


@pytest.mark.asyncio
async def test_price_drift_within_tolerance_proceeds(env):
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    env.settings.price_drift_tolerance_percent = 100  # tolera hasta el doble
    user = await make_user(env, 540)
    env.hp.cost_multiplier = 1.5
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"


@pytest.mark.asyncio
async def test_admin_refund_revokes_credit(env):
    """Reembolso de un pedido EN REVISIÓN (crédito abonado, no consumido): la
    reversión oficial direction=revoke con request_id estable devuelve el
    importe REALMENTE abonado (250 = faltante del importe comercial), no el
    precio de venta (BUG-02/BUG-04).
    """
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    env.hp.fail_order_attempts = 5  # aprovisionamiento falla → revisión, crédito ya abonado
    user = await make_user(env, 550)
    invoice_id, _ = await make_paid_order(env, user, quantity=5, enable_live=True)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "review"
        ok = await bundle.orders.admin_cancel_and_revoke(order, admin_id=999, reason="prueba")
        await session.commit()
    assert ok is True
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "refunded"
        revokes = [t for t in env.hp._credit_movements.values() if t["direction"] == "revoke"]
        assert len(revokes) == 1
        assert revokes[0]["amount_cents"] == -250  # el faltante abonado, no los 400 de venta
        assert env.hp._customer_credit["tg-550"] == 0
        refunds = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "refund")
        )).scalars().all()
        assert len(refunds) == 1


@pytest.mark.asyncio
async def test_admin_refund_of_completed_order_hits_revoke_exceeds_credit(env):
    """Reembolso de un pedido COMPLETADO: el crédito ya fue consumido por la
    orden remota → el proveedor responde 409 revoke_exceeds_credit (oficial).
    Se maneja con diagnóstico al admin y el reembolso local queda registrado;
    NUNCA se revoca a ciegas ni se recalcula.
    """
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    user = await make_user(env, 551)
    invoice_id, _ = await make_paid_order(env, user, quantity=5, enable_live=True)  # completado
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "completed"
        assert env.hp._customer_credit["tg-551"] == 0  # la orden consumió el crédito
        ok = await bundle.orders.admin_cancel_and_revoke(order, admin_id=999, reason="post-entrega")
        await session.commit()
    assert ok is True
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalar_one()
        assert order.status == "refunded"
        revokes = [t for t in env.hp._credit_movements.values() if t["direction"] == "revoke"]
        assert revokes == []  # el proveedor rechazó: nada consumible que revocar
        assert any("revoke_exceeds_credit" in m for m in env.notifier.admin_messages)
        refunds = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "refund")
        )).scalars().all()
        assert len(refunds) == 1
