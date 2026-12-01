"""Arranque, menú principal, condiciones y soporte directo.

v1.5.0 — rediseño de la experiencia (menú minimal):
- El menú del cliente tiene SOLO 4 acciones: Comprar proxies, Mis proxies,
  Mis pedidos y Soporte. La guía, los términos sueltos, la cuenta y las
  facturas desaparecen del menú (las condiciones se consultan al aceptar la
  cotización; las facturas viven en el flujo de pago y en Mis pedidos).
- /start y /help limpian el estado FSM y muestran la bienvenida breve.
- «Volver al menú» es la salida universal de cualquier flujo.
- Soporte: contacto directo por Telegram (SIN flujo de tickets interno) más
  el canal de abuso/reclamaciones; las condiciones siguen accesibles desde
  la cotización y desde el soporte.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.keyboards import MenuCB, back_home, main_menu, support_keyboard
from app.bot.utils import safe_edit
from app.logging_setup import get_logger

logger = get_logger(__name__)

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bundle, user):
    await state.clear()
    await message.answer(texts.WELCOME, reply_markup=main_menu(user.role == "admin"))


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext, bundle, user):
    """v1.5.0: /help muestra la misma bienvenida breve — sin manual largo."""
    await state.clear()
    await message.answer(texts.WELCOME, reply_markup=main_menu(user.role == "admin"))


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


@router.callback_query(MenuCB.filter(F.action == "terms"))
async def menu_terms(call: CallbackQuery, state: FSMContext, bundle):
    """Condiciones completas (desde la cotización o el soporte).

    v1.5.0: NO limpia el estado FSM — si se llega desde la pantalla de
    cotización, «Acepto y continúo» en el mensaje anterior sigue siendo
    válido (la selección no se pierde por leer las condiciones).
    """
    version = await bundle.settings_svc.get_terms_version()
    await safe_edit(
        call.message,
        texts.TERMS_TEXT.format(version=version),
        reply_markup=back_home(),
    )
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "support"))
async def support_screen(call: CallbackQuery, state: FSMContext, bundle):
    """v1.5.0: soporte directo por Telegram — sin flujo de tickets.

    Un único canal (el contacto oficial) para consultas, abusos y
    reclamaciones; las condiciones quedan a un botón. Los tickets
    históricos se conservan en la base de datos y siguen visibles en el
    panel de administración.
    """
    await state.clear()
    username = (bundle.settings.support_username or "").strip().lstrip("@")
    if not username:
        # Canal no configurado: aviso honesto (sin datos ficticios) y alerta
        # al administrador para que configure SUPPORT_USERNAME.
        logger.warning("Pantalla de soporte sin SUPPORT_USERNAME configurado")
        await bundle.notifier.admin_alert(
            "⚠️ Un cliente abrió Soporte sin SUPPORT_USERNAME configurado: "
            "define el contacto oficial en el .env para habilitar el canal directo."
        )
        await safe_edit(call.message, texts.SUPPORT_UNCONFIGURED, reply_markup=support_keyboard(""))
    else:
        await safe_edit(
            call.message,
            texts.SUPPORT_MENU + f"\n\n➡️ <b>@{username}</b>",
            reply_markup=support_keyboard(username),
        )
    await call.answer()
