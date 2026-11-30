"""Soporte técnico: tickets de clientes con respuesta del administrador."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import SupportTicket, User
from app.services import audit


async def create_ticket(session, user: User, subject: str, message: str) -> SupportTicket:
    ticket = SupportTicket(
        user_id=user.id,
        subject=subject[:120],
        message=message[:4000],
    )
    session.add(ticket)
    await session.flush()
    await audit.log(
        session, "ticket.created", actor_type="client", actor_id=user.telegram_id,
        entity_type="ticket", entity_id=ticket.id, data={"subject": ticket.subject},
    )
    return ticket


async def open_tickets(session, limit: int = 20) -> list[SupportTicket]:
    res = await session.execute(
        select(SupportTicket).where(SupportTicket.status == "open").order_by(SupportTicket.id).limit(limit)
    )
    return list(res.scalars())


async def tickets_for_user(session, user_id: int, limit: int = 10) -> list[SupportTicket]:
    res = await session.execute(
        select(SupportTicket).where(SupportTicket.user_id == user_id).order_by(SupportTicket.id.desc()).limit(limit)
    )
    return list(res.scalars())


async def reply_ticket(session, ticket_id: int, reply: str, admin_telegram_id: int | None) -> SupportTicket | None:
    ticket = await session.get(SupportTicket, ticket_id)
    if ticket is None:
        return None
    ticket.admin_reply = reply[:4000]
    ticket.status = "answered"
    ticket.handled_by = admin_telegram_id
    await session.flush()
    await audit.log(
        session, "ticket.answered", actor_type="admin", actor_id=admin_telegram_id,
        entity_type="ticket", entity_id=ticket.id,
    )
    return ticket


async def close_ticket(session, ticket_id: int, admin_telegram_id: int | None) -> SupportTicket | None:
    ticket = await session.get(SupportTicket, ticket_id)
    if ticket is None:
        return None
    ticket.status = "closed"
    ticket.handled_by = admin_telegram_id
    await session.flush()
    await audit.log(
        session, "ticket.closed", actor_type="admin", actor_id=admin_telegram_id,
        entity_type="ticket", entity_id=ticket.id,
    )
    return ticket
