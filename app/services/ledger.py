"""Libro contable inmutable.

Cada ingreso, costo, comisión y devolución se registra como asiento
(debit/credit en céntimos). Nunca se borra ni se edita: las correcciones son
asientos compensatorios con reversal_of_id. Con el libro se puede reconstruir
el origen de cada movimiento.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select

from app.db.models import LedgerEntry


async def record(
    session,
    entry_type: str,
    *,
    debit_cents: int = 0,
    credit_cents: int = 0,
    order_id: int | None = None,
    payment_id: int | None = None,
    description: str = "",
    created_by: str = "system",
    reversal_of_id: int | None = None,
) -> LedgerEntry:
    entry = LedgerEntry(
        entry_type=entry_type,
        debit_cents=debit_cents,
        credit_cents=credit_cents,
        order_id=order_id,
        payment_id=payment_id,
        description=description,
        created_by=created_by,
        reversal_of_id=reversal_of_id,
    )
    session.add(entry)
    await session.flush()
    return entry


async def sums_by_type(session, start: datetime | None = None, end: datetime | None = None) -> dict[str, dict[str, int]]:
    """{entry_type: {debit, credit}} dentro de una ventana temporal (created_at)."""
    q = select(
        LedgerEntry.entry_type,
        func.coalesce(func.sum(LedgerEntry.debit_cents), 0),
        func.coalesce(func.sum(LedgerEntry.credit_cents), 0),
    ).group_by(LedgerEntry.entry_type)
    if start is not None:
        q = q.where(LedgerEntry.created_at >= start)
    if end is not None:
        q = q.where(LedgerEntry.created_at < end)
    res = await session.execute(q)
    out: dict[str, dict[str, int]] = {}
    for entry_type, debit, credit in res.all():
        out[entry_type] = {"debit": int(debit), "credit": int(credit)}
    for t in ("revenue", "cost", "fee", "refund", "adjustment"):
        out.setdefault(t, {"debit": 0, "credit": 0})
    return out


def gross_profit_cents(sums: dict[str, dict[str, int]]) -> int:
    """Beneficio bruto = ingresos − costos − comisiones (sin devoluciones)."""
    revenue = sums.get("revenue", {}).get("credit", 0) - sums.get("revenue", {}).get("debit", 0)
    cost = sums.get("cost", {}).get("debit", 0) - sums.get("cost", {}).get("credit", 0)
    fee = sums.get("fee", {}).get("debit", 0) - sums.get("fee", {}).get("credit", 0)
    return revenue - cost - fee


def net_profit_cents(sums: dict[str, dict[str, int]]) -> int:
    """Beneficio neto = beneficio bruto − devoluciones ± ajustes."""
    gross = gross_profit_cents(sums)
    refunds = sums.get("refund", {}).get("debit", 0) - sums.get("refund", {}).get("credit", 0)
    adjustments = sums.get("adjustment", {}).get("credit", 0) - sums.get("adjustment", {}).get("debit", 0)
    return gross - refunds + adjustments


async def entries_for_order(session, order_id: int) -> list[LedgerEntry]:
    res = await session.execute(
        select(LedgerEntry).where(LedgerEntry.order_id == order_id).order_by(LedgerEntry.id)
    )
    return list(res.scalars())
