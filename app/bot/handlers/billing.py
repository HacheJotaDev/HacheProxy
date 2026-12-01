"""«Mis pedidos»: historial del cliente con verificación de pago.

v1.5.0 — rediseño de la experiencia:
- La pantalla «Pagos y facturas» desaparece (función duplicada): cada pedido
  lleva su propio botón de verificación y su factura vive en el flujo de pago.
  Las facturas se consultan desde el propio pedido.
- Lista compacta: estado, número y total; un botón por pedido para ver su
  estado real consultando la API oficial de NOWPayments.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.keyboards import MenuCB, PayCB, btn, history_keyboard, kb
from app.bot.utils import STATUS_SHORT, esc, fmt_usd, safe_edit

router = Router(name="billing")


def _empty_keyboard() -> object:
    return kb([
        [btn("🛒 Comprar proxies", MenuCB(action="buy").pack())],
        [btn("« Volver al menú", MenuCB(action="home").pack())],
    ])


@router.callback_query(MenuCB.filter(F.action == "history"))
async def history_menu(call: CallbackQuery, bundle, user):
    orders = await bundle.orders.orders_for_user(user.id, limit=10)
    if not orders:
        await safe_edit(
            call.message,
            "<b>📋 Mis pedidos</b>\n\nTodavía no has realizado pedidos.",
            reply_markup=_empty_keyboard(),
        )
        await call.answer()
        return
    lines = ["<b>📋 Mis pedidos</b>", ""]
    rows = []
    for o in orders:
        status = STATUS_SHORT.get(o.status, o.status)
        lines.append(f"· {status} {esc(o.number)} — {fmt_usd(o.total_cents)}")
        rows.append([btn(f"Ver estado · {esc(o.number)}", PayCB(action="check", order_id=o.id).pack())])
    await safe_edit(call.message, "\n".join(lines), history_keyboard(rows))
    await call.answer()
