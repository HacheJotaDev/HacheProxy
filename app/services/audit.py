"""Registro de auditoría: toda acción administrativa y operación sensible queda
registrada con actor, entidad y datos. Los registros financieros nunca se
borran; las correcciones van como movimientos compensatorios."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import AuditLog


async def log(
    session,
    action: str,
    *,
    actor_type: str = "system",
    actor_id: int | None = None,
    entity_type: str | None = None,
    entity_id: str | int | None = None,
    data: dict | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            data=data or {},
        )
    )


async def tail(session, limit: int = 20) -> list[AuditLog]:
    res = await session.execute(
        select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    )
    return list(res.scalars())


async def by_entity(session, entity_type: str, entity_id: str | int, limit: int = 50) -> list[AuditLog]:
    res = await session.execute(
        select(AuditLog)
        .where(AuditLog.entity_type == entity_type, AuditLog.entity_id == str(entity_id))
        .order_by(AuditLog.id.desc())
        .limit(limit)
    )
    return list(res.scalars())
