"""Arranque, menú principal, guía y términos."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.keyboards import MenuCB, main_menu
from app.bot.utils import safe_edit
from app.services.settings_service import SettingsService

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, bundle, user):
    await message.answer(texts.WELCOME, reply_markup=main_menu(user.role == "admin"))


@router.message(Command("help"))
async def cmd_help(message: Message, user):
    await message.answer(texts.GUIDE_TEXT, reply_markup=main_menu(user.role == "admin"))


@router.callback_query(MenuCB.filter(F.action == "home"))
async def menu_home(call: CallbackQuery, user):
    await safe_edit(
        call.message, texts.MENU_TITLE, main_menu(user.role == "admin")
    )
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "guide"))
async def menu_guide(call: CallbackQuery):
    await safe_edit(call.message, texts.GUIDE_TEXT, reply_markup=None)
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "terms"))
async def menu_terms(call: CallbackQuery, bundle):
    version = await bundle.settings_svc.get_terms_version()
    await safe_edit(call.message, texts.TERMS_TEXT.format(version=version), reply_markup=None)
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "account"))
async def menu_account_redirect(call: CallbackQuery, bundle, user):
    from app.bot.handlers.account import render_account

    await safe_edit(call.message, await render_account(bundle, user), reply_markup=None)
    await call.answer()
