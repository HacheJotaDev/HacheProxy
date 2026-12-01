"""Gestión de usuarios: alta automática, roles, suspensión y estadísticas."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from app.config import Settings
from app.db.models import Order, User
from app.services import audit


async def get_or_create(
    session,
    settings: Settings,
    telegram_id: int,
    *,
    username: str | None = None,
    full_name: str | None = None,
) -> User:
    user = (
        await session.execute(select(User).where(User.telegram_id == telegram_id))
    ).scalar_one_or_none()
    if user is None:
        role = "admin" if telegram_id in settings.admin_id_list else "client"
        user = User(
            telegram_id=telegram_id,
            username=username,
            full_name=full_name,
            role=role,
        )
        session.add(user)
        await session.flush()
        await audit.log(
            session, "user.created",
            actor_type="client", actor_id=telegram_id, entity_type="user", entity_id=user.id,
            data={"role": role},
        )
    else:
        changed = False
        if username is not None and user.username != username:
            user.username = username
            changed = True
        if full_name is not None and user.full_name != full_name:
            user.full_name = full_name
            changed = True
        if telegram_id in settings.admin_id_list and user.role != "admin":
            user.role = "admin"
            changed = True
        if changed:
            await session.flush()
    return user


async def get_by_telegram_id(session, telegram_id: int) -> User | None:
    res = await session.execute(select(User).where(User.telegram_id == telegram_id))
    return res.scalar_one_or_none()


async def suspend(session, user: User, reason: str, actor_id: int | None = None) -> None:
    user.status = "suspended"
    user.suspension_reason = reason[:500]
    await session.flush()
    await audit.log(
        session, "user.suspended",
        actor_type="admin" if actor_id else "system", actor_id=actor_id,
        entity_type="user", entity_id=user.id, data={"reason": reason},
    )


async def unsuspend(session, user: User, actor_id: int | None = None) -> None:
    user.status = "active"
    user.suspension_reason = None
    await session.flush()
    await audit.log(
        session, "user.unsuspended",
        actor_type="admin" if actor_id else "system", actor_id=actor_id,
        entity_type="user", entity_id=user.id,
    )


async def accept_terms(session, user: User, version: str) -> None:
    user.terms_accepted_version = version
    user.terms_accepted_at = datetime.now(timezone.utc)
    await session.flush()


async def user_stats(session, user: User) -> dict:
    """v1.8.3: SOLO pedidos reales — los intentos de compra cancelados o
    fallidos ya no cuentan (antes la ficha llegaba a «Pedidos: 3
    (1 completados)» con una única compra real). Así la ficha cuadra con
    la línea «Pedidos» del dashboard y con «Total gastado»."""
    no_reales = ("cancelled", "failed")
    orders_total = (
        await session.execute(
            select(func.count(Order.id)).where(
                Order.user_id == user.id, Order.status.notin_(no_reales)
            )
        )
    ).scalar_one()
    orders_completed = (
        await session.execute(
            select(func.count(Order.id)).where(Order.user_id == user.id, Order.status == "completed")
        )
    ).scalar_one()
    return {
        "total_orders": int(orders_total),
        "completed_orders": int(orders_completed),
        "total_spent_cents": int(user.total_spent_cents),
    }


async def orders_count_by_user(session, user_ids: list[int]) -> dict[int, int]:
    """v1.8.3: pedidos REALES por usuario (sin intentos cancelados/fallidos),
    para pintar la actividad de cada cliente en la lista del panel."""
    if not user_ids:
        return {}
    no_reales = ("cancelled", "failed")
    res = await session.execute(
        select(Order.user_id, func.count(Order.id))
        .where(Order.user_id.in_(user_ids), Order.status.notin_(no_reales))
        .group_by(Order.user_id)
    )
    return {uid: int(n) for uid, n in res.all()}


async def list_users(session, limit: int = 20) -> list[User]:
    res = await session.execute(select(User).order_by(User.id.desc()).limit(limit))
    return list(res.scalars())
