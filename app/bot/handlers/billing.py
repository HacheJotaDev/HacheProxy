"""Pagos y facturas + historial de pedidos del cliente."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.keyboards import MenuCB, PayCB, back_home, kb, btn, order_status_keyboard
from app.bot.utils import STATUS_LABELS, esc, fmt_order, safe_edit
from app.money import fmt_usd

router = Router(name="billing")


@router.callback_query(MenuCB.filter(F.action == "payments"))
async def payments_menu(call: CallbackQuery, bundle, user, session):
    from sqlalchemy import select
    from app.db.models import Payment

    res = await session.execute(
        select(Payment).where(Payment.user_id == user.id).order_by(Payment.id.desc()).limit(5)
    )
    payments = list(res.scalars())
    if not payments:
        await safe_edit(call.message, "No tienes facturas registradas todavía.", reply_markup=back_home())
        await call.answer()
        return
    lines = ["<b>💳 Últimas facturas</b>", ""]
    rows = []
    for p in payments:
        status = esc(p.payment_status or p.invoice_status or "waiting")
        lines.append(
            f"• <code>{esc(p.invoice_id or '')}</code> — {fmt_usd(p.price_amount_usd_cents)} — {status}"
        )
        rows.append([btn(f"🔄 Verificar {p.invoice_id[:12]}", PayCB(action="check", order_id=p.order_id).pack())])
    rows.append([btn("🏠 Menú", MenuCB(action="home").pack())])
    await safe_edit(call.message, "\n".join(lines) + "\n\nLa verificación consulta la API oficial de NOWPayments.", kb(rows))
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "history"))
async def history_menu(call: CallbackQuery, bundle, user):
    orders = await bundle.orders.orders_for_user(user.id, limit=10)
    if not orders:
        await safe_edit(call.message, "Sin pedidos todavía.", reply_markup=back_home())
        await call.answer()
        return
    lines = ["<b>📋 Historial de pedidos</b>", ""]
    rows = []
    for o in orders:
        lines.append(f"• {STATUS_LABELS.get(o.status, o.status)} — {esc(o.number)} — {fmt_usd(o.total_cents)}")
        rows.append([btn(f"Ver {esc(o.number)}", PayCB(action="check", order_id=o.id).pack())])
    rows.append([btn("🏠 Menú", MenuCB(action="home").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))
    await call.answer()
