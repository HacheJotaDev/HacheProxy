"""Reportes de abuso y usos no legítimos.

El servicio está orientado a usos legítimos y autorizados: intrusiones, robo de
credenciales, fraude, spam o evasión de controles de seguridad están prohibidos
por las condiciones de uso. Los reportes quedan trazados y pueden derivar en
suspensión de cuentas (decisión del administrador).
"""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import AbuseReport
from app.services import audit

CATEGORIES = ("fraud", "spam", "scanning", "other")


async def create_report(
    session,
    category: str,
    details: str,
    *,
    reporter_user_id: int | None = None,
    subject_user_id: int | None = None,
    order_id: int | None = None,
) -> AbuseReport:
    report = AbuseReport(
        reporter_user_id=reporter_user_id,
        subject_user_id=subject_user_id,
        order_id=order_id,
        category=category if category in CATEGORIES else "other",
        details=details[:4000],
    )
    session.add(report)
    await session.flush()
    await audit.log(
        session, "abuse.reported",
        actor_type="client" if reporter_user_id else "system",
        entity_type="abuse_report", entity_id=report.id,
        data={"category": report.category, "order_id": order_id},
    )
    return report


async def open_reports(session, limit: int = 20) -> list[AbuseReport]:
    res = await session.execute(
        select(AbuseReport).where(AbuseReport.status.in_(("open", "reviewing"))).order_by(AbuseReport.id).limit(limit)
    )
    return list(res.scalars())


async def resolve_report(
    session, report_id: int, resolution: str, admin_telegram_id: int | None, status: str = "resolved"
) -> AbuseReport | None:
    report = await session.get(AbuseReport, report_id)
    if report is None:
        return None
    report.status = status
    report.resolution = resolution[:2000]
    report.handled_by = admin_telegram_id
    await session.flush()
    await audit.log(
        session, "abuse.resolved", actor_type="admin", actor_id=admin_telegram_id,
        entity_type="abuse_report", entity_id=report.id, data={"status": status},
    )
    return report
