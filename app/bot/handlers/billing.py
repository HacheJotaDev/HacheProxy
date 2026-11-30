"""Pagos y facturas + historial de pedidos del cliente.

v1.1:
- Guard de invoice_id nulo en las etiquetas de botón (BUG-104: un pago sin
  invoice_id provocaba TypeError y pantalla rota).
- Estados de factura con etiquetas legibles en lugar de cadenas crudas del
  proveedor.
- La lista de pedidos enlaza a su pantalla de estado (verifica contra la API
  oficial y muestra el detalle): la etiqueta lo dice claramente (BUG-120).
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.keyboards import (
    MenuCB,
    PayCB,
    btn,
    home_btn,
    kb,
    payments_keyboard,
)
from app.bot.utils import INVOICE_STATUS_LABELS, STATUS_SHORT, esc, fmt_usd, safe_edit

router = Router(name="billing")


def _empty_keyboard() -> object:
    return kb([
        [btn("🛒 Comprar proxies", MenuCB(action="buy").pack())],
        [home_btn()],
    ])


@router.callback_query(MenuCB.filter(F.action == "payments"))
async def payments_menu(call: CallbackQuery, bundle, user, session):
    from sqlalchemy import select

    from app.db.models import Payment

    res = await session.execute(
        select(Payment).where(Payment.user_id == user.id).order_by(Payment.id.desc()).limit(5)
    )
    payments = list(res.scalars())
    if not payments:
        await safe_edit(
            call.message,
            "<b>💳 Pagos y facturas</b>\n\n"
            "Aún no tienes facturas. Se generan al aceptar una cotización de compra.",
            reply_markup=_empty_keyboard(),
        )
        await call.answer()
        return
    lines = ["<b>💳 Últimas facturas</b>", ""]
    rows = []
    for p in payments:
        status_raw = p.payment_status or p.invoice_status or "waiting"
        status = INVOICE_STATUS_LABELS.get(status_raw, status_raw)
        label = f"…{(p.invoice_id or '')[-10:]}" if p.invoice_id else f"#{p.id}"
        lines.append(f"· {esc(label)} — {fmt_usd(p.price_amount_usd_cents)} — {status}")
        rows.append([btn(f"🔄 Verificar {esc(label)}", PayCB(action="check", order_id=p.order_id).pack())])
    lines.append("\n<i>La verificación consulta la API oficial de NOWPayments.</i>")
    await safe_edit(call.message, "\n".join(lines), payments_keyboard(rows))
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "history"))
async def history_menu(call: CallbackQuery, bundle, user):
    orders = await bundle.orders.orders_for_user(user.id, limit=10)
    if not orders:
        await safe_edit(
            call.message,
            "<b>🧾 Historial de pedidos</b>\n\nTodavía no has realizado pedidos.",
            reply_markup=_empty_keyboard(),
        )
        await call.answer()
        return
    lines = ["<b>🧾 Historial de pedidos</b>", ""]
    rows = []
    for o in orders:
        status = STATUS_SHORT.get(o.status, o.status)
        lines.append(f"· {status} {esc(o.number)} — {fmt_usd(o.total_cents)}")
        rows.append([btn(f"Ver estado · {esc(o.number)}", PayCB(action="check", order_id=o.id).pack())])
    rows.append([btn("📦 Mis productos", MenuCB(action="products").pack())])
    await safe_edit(call.message, "\n".join(lines), payments_keyboard(rows))
    await call.answer()
