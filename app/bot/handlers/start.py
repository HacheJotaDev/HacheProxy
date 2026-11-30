"""Arranque, menú principal, guía y términos.

v1.1 — navegación:
- /start y /help limpian el estado FSM (antes dejaban flujos a medias: el
  siguiente texto del usuario se lo tragaba el handler del estado viejo).
- «Menú principal» también limpia el estado: es la salida universal de
  cualquier flujo (cantidad, moneda, ticket, generación de líneas, entrada
  de admin). Ninguna pantalla informativa se queda sin salida.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.keyboards import info_keyboard, main_menu, MenuCB
from app.bot.utils import safe_edit

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bundle, user):
    await state.clear()
    # v1.3.0: sin notas de modo demostración — el arranque comercial solo es
    # posible con el proveedor real (ver main.require_live_integrations).
    await message.answer(texts.WELCOME, reply_markup=main_menu(user.role == "admin"))


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext, bundle, user):
    await state.clear()
    await message.answer(texts.GUIDE_TEXT, reply_markup=info_keyboard())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, user):
    """Salida explícita de cualquier flujo con pasos (también como /cancel)."""
    if await state.get_state() is None:
        await message.answer("No hay ninguna operación en curso.", reply_markup=main_menu(user.role == "admin"))
        return
    await state.clear()
    await message.answer("✕ Operación cancelada.", reply_markup=main_menu(user.role == "admin"))


@router.callback_query(MenuCB.filter(F.action == "home"))
async def menu_home(call: CallbackQuery, state: FSMContext, user):
    await state.clear()
    await safe_edit(call.message, texts.MENU_TITLE, main_menu(user.role == "admin"))
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "cancel_flow"))
async def cancel_flow(call: CallbackQuery, state: FSMContext, user):
    await state.clear()
    await safe_edit(call.message, "✕ Operación cancelada.", main_menu(user.role == "admin"))
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "guide"))
async def menu_guide(call: CallbackQuery):
    await safe_edit(call.message, texts.GUIDE_TEXT, reply_markup=info_keyboard())
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "terms"))
async def menu_terms(call: CallbackQuery, bundle):
    version = await bundle.settings_svc.get_terms_version()
    await safe_edit(call.message, texts.TERMS_TEXT.format(version=version), reply_markup=info_keyboard())
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "account"))
async def menu_account_redirect(call: CallbackQuery, bundle, user):
    from app.bot.handlers.account import account_screen

    text, keyboard = await account_screen(bundle, user)
    await safe_edit(call.message, text, reply_markup=keyboard)
    await call.answer()
