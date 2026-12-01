"""Pruebas de integración: flujo comercial completo, cantidades y límites."""

import pytest
from sqlalchemy import select

from app.db.models import LedgerEntry, Order, User
from app.services import ledger as ledger_service
from app.services.orders import LimitsExceeded, QuantityError


@pytest.mark.asyncio
async def test_full_happy_path(env):
    """Catálogo → pedido → factura → pago verificado → aprovisionamiento → entrega."""
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    user = await make_user(env, 200)
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)
    assert outcome["status"] == "processed"
    assert outcome.get("outcome") == "paid"

    async with env.sm() as session:
        orders = (await session.execute(select(Order).where(Order.user_id == user.id))).scalars().all()
        assert len(orders) == 1
        order = orders[0]
        assert order.status == "completed"
        assert order.provider_order_id is not None
        # Entrega: plan con id para generar líneas
        assert order.result and "plan_id" in order.result

        # Contadores del usuario
        fresh_user = await session.get(User, user.id)
        assert fresh_user.total_orders == 1
        assert fresh_user.total_spent_cents == order.total_cents

        # Libro contable: ingreso, costo y comisión estimada presentes
        entries = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.order_id == order.id)
        )).scalars().all()
        types = {e.entry_type for e in entries}
        assert "revenue" in types and "cost" in types
        revenue = sum(e.credit_cents - e.debit_cents for e in entries if e.entry_type == "revenue")
        cost = sum(e.debit_cents - e.credit_cents for e in entries if e.entry_type == "cost")
        fee = sum(e.debit_cents - e.credit_cents for e in entries if e.entry_type == "fee")
        assert revenue == order.total_cents
        # Costo del mock: 40c/GB * 5 = 200c (tarifa real negociada del socio)
        assert cost == 200
        # Beneficio bruto coherente (ingresos − costos − comisiones)
        sums = await ledger_service.sums_by_type(session)
        assert ledger_service.gross_profit_cents(sums) == revenue - cost - fee

        # Balance del proveedor: 50000 - 200
        assert env.hp.balance_cents == 50_000 - 200


@pytest.mark.asyncio
async def test_gate_disabled_sends_paid_order_to_review(env):
    """Con LIVE_ORDERS_ENABLED=false el pedido pagado queda en revisión (no se aprovisiona)."""
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    user = await make_user(env, 210)
    invoice_id, outcome = await make_paid_order(env, user, quantity=1, enable_live=False)
    assert outcome["status"] == "processed"

    from sqlalchemy import select as sel
    async with env.sm() as session:
        order = (await session.execute(sel(Order))).scalar_one()
        assert order.status == "review"
        assert "LIVE_ORDERS_ENABLED" in (order.review_reason or "")
        assert env.hp.balance_cents == 50_000  # sin cargos al proveedor
        # y el admin fue alertado
        assert any("en revisión" in m for m in env.notifier.admin_messages)


@pytest.mark.asyncio
async def test_quantity_bounds(env):
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 220)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        with pytest.raises(QuantityError):
            await bundle.orders.create_order(user, product, 0, terms_version="t")
        # max_quantity del mock residential-lite = 500
        with pytest.raises(QuantityError):
            await bundle.orders.create_order(user, product, 501, terms_version="t")


@pytest.mark.asyncio
async def test_purchase_limits(env):
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 230)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        for _ in range(3):
            await bundle.orders.create_order(user, product, 1, terms_version="t")
        with pytest.raises(LimitsExceeded):
            await bundle.orders.create_order(user, product, 1, terms_version="t")


@pytest.mark.asyncio
async def test_amount_limit_blocks(env):
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 240)
    # límite por operación: 10.00 USD
    env.settings.max_order_amount_cents = 1000
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        with pytest.raises(LimitsExceeded):
            await bundle.orders.create_order(user, product, 100, terms_version="t")


@pytest.mark.asyncio
async def test_factura_sin_moneda_preasignada(env):
    """v1.6.0: la factura se emite SIN moneda (se elige en la página de
    NOWPayments): ya no hay mínimo por moneda gestionado dentro de Telegram
    para pedidos por GB; cualquier importe pasa a la página alojada."""
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 250)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        # Un pedido de 1 GB ($2.00 en mock) y otro de 5 GB: ambos obtienen
        # factura alojada sin moneda preasignada.
        order, _ = await bundle.orders.create_order(user, product, 1, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order)
        assert payment.invoice_id and payment.invoice_url
        assert payment.pay_currency is None
        order2, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        payment2 = await bundle.payments.create_invoice_for_order(order2)
        assert payment2.invoice_url and payment2.pay_currency is None


@pytest.mark.asyncio
async def test_factura_hosted_sin_dominio_publico(env):
    """v1.6.0: sin PUBLIC_BASE_URL la factura sigue siendo ALOJADA (nunca
    directa): el gate de dominio desapareció con el pago directo."""
    from tests.conftest import make_user, seed_catalog

    product = await seed_catalog(env)
    user = await make_user(env, 260)
    env.settings.public_base_url = ""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order, _ = await bundle.orders.create_order(user, product, 5, terms_version="t")
        payment = await bundle.payments.create_invoice_for_order(order)
        assert payment.invoice_id
        assert payment.invoice_url
        assert payment.payment_id is None  # llega por IPN o por descubrimiento


@pytest.mark.asyncio
async def test_product_disabled_not_sellable(env):
    from tests.conftest import seed_catalog

    product = await seed_catalog(env, enabled=False)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        sellable = await bundle.catalog.list_sellable()
        assert all(p.id != product.id for p in sellable)
