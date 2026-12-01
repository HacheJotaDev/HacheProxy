"""Arranque, menú principal y contacto directo.

v1.6.2 — rediseño limpio:
- /start y /help muestran la bienvenida breve y el menú.
- Menú del cliente: Comprar proxies, Mis proxies, Mis pedidos y —solo si hay
  contacto configurado— un botón URL «✉️ Contacto». SIN pantalla de soporte
  ni de condiciones dentro del bot (menos pantallas, menos ruido).
- «Volver al menú» es la salida universal de cualquier flujo.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.keyboards import MenuCB, main_menu
from app.bot.utils import esc, enviar, safe_edit

router = Router(name="start")


def _menu(user, bundle):
    """Menú del cliente con el contacto oficial (si está configurado)."""
    username = (bundle.settings.support_username or "").strip().lstrip("@")
    return main_menu(user.role == "admin", support_username=username)


def _welcome(message: Message, bundle) -> str:
    """v1.6.3: bienvenida personal (saludo por nombre) en estilo caja; el
    pie «⭐️ Contacto» solo aparece con contacto oficial configurado."""
    name = (message.from_user.first_name or "").strip()
    greeting = f"👋 Hola, <b>{esc(name)}</b>" if name else "👋 ¡Hola!"
    text = texts.WELCOME.format(greeting=greeting)
    username = (bundle.settings.support_username or "").strip().lstrip("@")
    if username:
        text += f"\n\n⭐️ Contacto: @{esc(username)}"
    return text


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bundle, user):
    await state.clear()
    # v1.7.0: la bienvenida sale con EMOJIS PREMIUM (tg-emoji; degradación
    # elegante a emoji normal si el bot aún no tiene nombres en Fragment).
    # v1.8.2: `enviar` añade la degradación automática de los iconos premium
    # de los botones (Bot API 9.4).
    await enviar(message, _welcome(message, bundle), _menu(user, bundle))


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext, bundle, user):
    """v1.6.2: /help muestra la misma bienvenida breve — sin manual largo."""
    await state.clear()
    await enviar(message, _welcome(message, bundle), _menu(user, bundle))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, bundle, user):
    """Salida explícita de cualquier flujo con pasos (también como /cancel)."""
    if await state.get_state() is None:
        await enviar(message, "No hay ninguna operación en curso.", _menu(user, bundle))
        return
    await state.clear()
    await enviar(message, "✕ Operación cancelada.", _menu(user, bundle))


@router.callback_query(MenuCB.filter(F.action == "home"))
async def menu_home(call: CallbackQuery, state: FSMContext, bundle, user):
    await state.clear()
    await safe_edit(call.message, texts.MENU_TITLE, _menu(user, bundle))
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "cancel_flow"))
async def cancel_flow(call: CallbackQuery, state: FSMContext, bundle, user):
    await state.clear()
    await safe_edit(call.message, "✕ Operación cancelada.", _menu(user, bundle))
    await call.answer()
