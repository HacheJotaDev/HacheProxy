"""Cuenta del usuario + soporte (tickets).

v1.1:
- La pantalla de cuenta tiene salida (antes quedaba sin botones) y accesos
  directos a los datos propios.
- Soporte: pantalla propia con contacto directo vía SUPPORT_USERNAME
  (existía en configuración pero nunca se mostraba, BUG-112) y flujo de
  ticket con cancelación en cada paso (antes el usuario quedaba encerrado
  en el flujo sin más salida que escribir o reiniciar con /start).
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.keyboards import MenuCB, account_keyboard, back_home, support_keyboard, ticket_cancel
from app.bot.states import SupportStates
from app.bot.utils import esc, safe_edit
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services import support as support_service
from app.services import users as users_service

logger = get_logger(__name__)

router = Router(name="account")


async def account_screen(bundle, user) -> tuple[str, object]:
    """Pantalla de cuenta: texto + teclado (reutilizada desde el menú)."""
    stats = await users_service.user_stats(bundle.session, user)
    accepted = user.terms_accepted_version or "pendiente de aceptar"
    has_orders = stats["total_orders"] > 0
    text = (
        "<b>👤 Mi cuenta</b>\n\n"
        f"· ID de Telegram: <code>{user.telegram_id}</code>\n"
        f"· Usuario: @{esc(user.username or '—')}\n"
        f"· Estado: <b>{'✅ activa' if user.status == 'active' else '⛔ suspendida'}</b>\n\n"
        f"<b>Actividad</b>\n"
        f"· Pedidos: {stats['total_orders']} ({stats['completed_orders']} completados)\n"
        f"· Total gastado: {fmt_usd(stats['total_spent_cents'])}\n\n"
        f"<b>Condiciones</b>\n"
        f"· Versión aceptada: {esc(accepted)}\n"
        f"· Miembro desde: {user.created_at:%Y-%m-%d}"
    )
    if user.status == "suspended":
        text += f"\n\n⚠️ Motivo de suspensión: {esc(user.suspension_reason or 'no especificado')}"
    return text, account_keyboard(has_orders)


async def render_account(bundle, user) -> str:
    """Solo el texto de la cuenta (compatibilidad con redirecciones internas)."""
    text, _kb = await account_screen(bundle, user)
    return text


@router.callback_query(MenuCB.filter(F.action == "account"))
async def menu_account(call: CallbackQuery, bundle, user):
    text, keyboard = await account_screen(bundle, user)
    await safe_edit(call.message, text, reply_markup=keyboard)
    await call.answer()


# ---------------------------------------------------------------- soporte


@router.callback_query(MenuCB.filter(F.action == "support"))
async def support_menu(call: CallbackQuery, state: FSMContext, bundle):
    await state.clear()
    username = (bundle.settings.support_username or "").strip().lstrip("@")
    await safe_edit(call.message, texts.SUPPORT_MENU, support_keyboard(username))
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "new_ticket"))
async def support_new_ticket(call: CallbackQuery, state: FSMContext):
    await state.set_state(SupportStates.waiting_subject)
    await safe_edit(call.message, texts.SUPPORT_ASK_SUBJECT, reply_markup=ticket_cancel())
    await call.answer()


@router.message(SupportStates.waiting_subject, F.text)
async def support_subject(message: Message, state: FSMContext):
    await state.update_data(ticket_subject=(message.text or "")[:120])
    await state.set_state(SupportStates.waiting_message)
    await message.answer(texts.SUPPORT_ASK_MESSAGE, reply_markup=ticket_cancel())


@router.message(SupportStates.waiting_message, F.text)
async def support_message(message: Message, state: FSMContext, bundle, user):
    data = await state.get_data()
    subject = data.get("ticket_subject") or "Consulta"
    ticket = await support_service.create_ticket(bundle.session, user, subject, message.text or "")
    await state.clear()
    await message.answer(
        texts.SUPPORT_TICKET_CREATED.format(ticket_id=ticket.id),
        reply_markup=back_home(),
    )
    await bundle.notifier.admin_alert(
        f"🛟 Ticket #{ticket.id} de @{esc(user.username or user.telegram_id)}: {esc(ticket.subject)}"
    )
