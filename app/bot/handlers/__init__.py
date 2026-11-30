"""Routers del bot."""

from aiogram import Router

from app.bot.handlers.account import router as account_router
from app.bot.handlers.admin import router as admin_router
from app.bot.handlers.admin_ops import router as admin_ops_router
from app.bot.handlers.billing import router as billing_router
from app.bot.handlers.products import router as products_router
from app.bot.handlers.purchase import router as purchase_router
from app.bot.handlers.start import router as start_router


def build_routers() -> Router:
    root = Router(name="root")
    # El handler FSM de administración debe registrarse antes que admin_ops
    root.include_routers(
        start_router,
        purchase_router,
        products_router,
        billing_router,
        account_router,
        admin_router,
        admin_ops_router,
    )
    return root
