"""Cuenta del usuario + soporte (tickets)."""

from __future__ import annotations

from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.keyboards import MenuCB, back_home, main_menu
from app.bot.states import SupportStates
from app.bot.utils import esc, safe_edit
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services import support as support_service
from app.services import users as users_service

logger = get_logger(__name__)

router = Router(name="account")


async def render_account(bundle, user) -> str:
    stats = await users_service.user_stats(bundle.session, user)
    accepted = user.terms_accepted_version or "no aceptados"
    return (
        "<b>👤 Mi cuenta</b>\n\n"
        f"• ID de Telegram: <code>{user.telegram_id}</code>\n"
        f"• Usuario: @{esc(user.username or '—')}\n"
        f"• Estado: <b>{'✅ activa' if user.status == 'active' else '⛔ suspendida'}</b>\n"
        f"• Pedidos: {stats['total_orders']} ({stats['completed_orders']} completados)\n"
        f"• Total gastado: {fmt_usd(stats['total_spent_cents'])}\n"
        f"• Términos aceptados: {esc(accepted)}\n"
        f"• Miembro desde: {user.created_at:%Y-%m-%d}"
    )


@router.callback_query(MenuCB.filter(F.action == "support"))
async def support_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(SupportStates.waiting_subject)
    await safe_edit(call.message, texts.SUPPORT_INTRO, reply_markup=None)
    await call.answer()


@router.message(SupportStates.waiting_subject, F.text)
async def support_subject(message: Message, state: FSMContext):
    await state.update_data(ticket_subject=(message.text or "")[:120])
    await state.set_state(SupportStates.waiting_message)
    await message.answer("Ahora describe tu consulta en un mensaje.")


@router.message(SupportStates.waiting_message, F.text)
async def support_message(message: Message, state: FSMContext, bundle, user):
    data = await state.get_data()
    subject = data.get("ticket_subject") or "Consulta"
    ticket = await support_service.create_ticket(bundle.session, user, subject, message.text or "")
    await state.clear()
    await message.answer(
        f"✅ Ticket <b>#{ticket.id}</b> creado.\nTe responderemos por aquí. Guarda el número.",
        reply_markup=back_home(),
    )
    await bundle.notifier.admin_alert(
        f"🛟 Ticket #{ticket.id} de @{esc(user.username or user.telegram_id)}: {esc(ticket.subject)}"
    )
