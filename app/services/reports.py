"""Exportación de informes (CSV) para el panel de administrador."""

from __future__ import annotations

import csv
import io
from datetime import datetime

from sqlalchemy import select

from app.db.models import LedgerEntry, Order, Payment


def _dt(v: datetime | None) -> str:
    return v.isoformat(timespec="seconds") if v else ""


async def export_orders_csv(session, start: datetime, end: datetime) -> bytes:
    res = await session.execute(
        select(Order)
        .where(Order.created_at >= start, Order.created_at < end)
        .order_by(Order.created_at)
    )
    orders = list(res.scalars())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "number", "created_at", "status", "telegram_user_id", "product", "quantity", "unit",
        "total_usd", "cost_quote_usd", "fee_estimate_usd", "markup_percent",
        "invoice_status", "provider_order_id", "completed_at", "review_reason",
    ])
    for o in orders:
        writer.writerow([
            o.number, _dt(o.created_at), o.status, o.user_id, o.provider_product_id,
            o.quantity, o.unit_label, f"{o.total_cents / 100:.2f}", f"{o.cost_quote_cents / 100:.2f}",
            f"{o.fee_estimate_cents / 100:.2f}", str(o.markup_percent),
            o.provider_status, o.provider_order_id, _dt(o.completed_at), o.review_reason or "",
        ])
    return buf.getvalue().encode("utf-8")


async def export_ledger_csv(session, start: datetime, end: datetime) -> bytes:
    res = await session.execute(
        select(LedgerEntry)
        .where(LedgerEntry.created_at >= start, LedgerEntry.created_at < end)
        .order_by(LedgerEntry.id)
    )
    entries = list(res.scalars())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "created_at", "type", "debit_usd", "credit_usd", "order_id", "description", "created_by"])
    for e in entries:
        writer.writerow([
            e.id, _dt(e.created_at), e.entry_type, f"{e.debit_cents / 100:.2f}",
            f"{e.credit_cents / 100:.2f}", e.order_id or "", e.description, e.created_by,
        ])
    return buf.getvalue().encode("utf-8")


async def export_payments_csv(session, start: datetime, end: datetime) -> bytes:
    res = await session.execute(
        select(Payment)
        .where(Payment.created_at >= start, Payment.created_at < end)
        .order_by(Payment.id)
    )
    payments = list(res.scalars())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "created_at", "order_id", "invoice_id", "payment_id", "pay_currency",
        "expected_usd", "received_usd", "payment_status", "is_final",
    ])
    for p in payments:
        writer.writerow([
            p.id, _dt(p.created_at), p.order_id, p.invoice_id or "", p.payment_id or "",
            p.pay_currency or "", f"{p.price_amount_usd_cents / 100:.2f}",
            f"{(p.received_usd_cents or 0) / 100:.2f}", p.payment_status or "", p.is_final,
        ])
    return buf.getvalue().encode("utf-8")
