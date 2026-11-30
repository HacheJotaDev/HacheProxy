"""Autorización administrativa, aislamiento entre clientes y abuso."""

import pytest
from sqlalchemy import select

from app.db.models import AbuseReport, Order, User
from app.bot.middlewares import AdminFilter
from app.services import abuse as abuse_service
from app.services import support as support_service
from app.services import users as users_service
from app.services.orders import OrderError


@pytest.mark.asyncio
async def test_admin_filter_blocks_non_admins(env):
    from tests.conftest import make_user

    admin = await make_user(env, 999, role="admin")
    client = await make_user(env, 111)
    flt = AdminFilter()

    ok = await flt(None, {"user": admin, "settings": env.settings})
    bad = await flt(None, {"user": client, "settings": env.settings})
    none_user = await flt(None, {"user": None, "settings": env.settings})
    assert ok is True
    assert bad is False
    assert none_user is False


@pytest.mark.asyncio
async def test_client_isolation(env):
    """Un cliente nunca ve los pedidos de otro."""
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    alice = await make_user(env, 600)
    bob = await make_user(env, 601)
    await make_paid_order(env, alice, quantity=5, enable_live=True)

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = (await session.execute(select(Order))).scalar_one()
        # Alice puede ver su pedido
        seen = await bundle.orders.get_for_user(alice.id, order.id)
        assert seen is not None
        # Bob NO puede verlo
        not_seen = await bundle.orders.get_for_user(bob.id, order.id)
        assert not_seen is None
        # Los listados de Bob están vacíos
        bob_orders = await bundle.orders.orders_for_user(bob.id)
        assert bob_orders == []


@pytest.mark.asyncio
async def test_suspension_flow(env):
    from tests.conftest import make_user

    user = await make_user(env, 610)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        target = await session.get(User, user.id)
        await users_service.suspend(bundle.session, target, "uso abusivo detectado", actor_id=999)
        await session.commit()
    async with env.sm() as session:
        target = await session.get(User, user.id)
        assert target.status == "suspended"
        assert "abusivo" in target.suspension_reason
        await users_service.unsuspend(bundle.session, target, actor_id=999)
        await session.commit()
        assert (await session.get(User, user.id)).status == "active"


@pytest.mark.asyncio
async def test_abuse_report_lifecycle(env):
    from tests.conftest import make_user

    reporter = await make_user(env, 620)
    subject = await make_user(env, 621)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        report = await abuse_service.create_report(
            bundle.session, "spam", "El cliente envía spam masivo",
            reporter_user_id=reporter.id, subject_user_id=subject.id,
        )
        await session.commit()
        report_id = report.id
    async with env.sm() as session:
        reports = await abuse_service.open_reports(session)
        assert len(reports) == 1
        bundle = env.container.bundle(session)
        await abuse_service.resolve_report(session, report_id, "Cuenta suspendida", 999)
        await session.commit()
        remaining = await abuse_service.open_reports(session)
        assert remaining == []


@pytest.mark.asyncio
async def test_support_tickets(env):
    from tests.conftest import make_user

    user = await make_user(env, 630)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        ticket = await support_service.create_ticket(bundle.session, user, "Problema", "No puedo generar líneas")
        await session.commit()
        tid = ticket.id
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        tickets = await support_service.open_tickets(session)
        assert len(tickets) == 1
        await support_service.reply_ticket(session, tid, "Te ayudamos ahora", 999)
        await session.commit()
    async with env.sm() as session:
        tickets = await support_service.open_tickets(session)
        assert tickets == []


@pytest.mark.asyncio
async def test_audit_records_admin_actions(env):
    from tests.conftest import make_user, seed_catalog
    from app.services import audit as audit_service

    product = await seed_catalog(env)
    admin = await make_user(env, 999, role="admin")
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        await bundle.catalog.set_enabled(product.id, True, actor_id=999)
        await session.commit()
    async with env.sm() as session:
        entries = await audit_service.by_entity(session, "product", product.id)
        assert any(e.action == "product.enabled" for e in entries)
