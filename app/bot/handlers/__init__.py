"""Routers del bot.

Los routers son objetos a nivel de módulo (los decoradores registran handlers
al importar). `build_routers()` debe poder llamarse MÁS DE UNA VEZ por proceso:
desde v1.0.2 el supervisor reinicia run_bot ante fallos (BUG-003), y cada
reinicio reconstruye el árbol de routers. Por eso, antes de montar el árbol se
desconectan los routers de un posible árbol anterior (aiogram no ofrece detach
público; `_parent_router`/`sub_routers` son estables en toda la serie 3.x).

v1.1 — el router raíz registra además el manejador global de errores
(app.bot.error_handling): ninguna excepción de handler deja al usuario sin
respuesta ni mata la tarea de polling.
"""

from __future__ import annotations

from aiogram import Router

from app.bot.error_handling import make_error_handler
from app.bot.handlers.account import router as account_router
from app.bot.handlers.admin import router as admin_router
from app.bot.handlers.admin_ops import router as admin_ops_router
from app.bot.handlers.billing import router as billing_router
from app.bot.handlers.products import router as products_router
from app.bot.handlers.purchase import router as purchase_router
from app.bot.handlers.start import router as start_router

_ROOT_NAME = "root"


def _detach(router: Router) -> None:
    """Desconecta un router de su padre (si lo hay) para poder re-montarlo."""
    parent = router._parent_router  # noqa: SLF001 — API interna estable de aiogram 3
    if parent is not None:
        if router in parent.sub_routers:
            parent.sub_routers.remove(router)
        router._parent_router = None  # noqa: SLF001


def build_routers(notifier=None) -> Router:
    for child in (
        start_router, purchase_router, products_router, billing_router,
        account_router, admin_router, admin_ops_router,
    ):
        _detach(child)
    root = Router(name=_ROOT_NAME)
    # Manejador global de errores: registrado en la raíz, actúa para todos los
    # sub-routers. Sin notifier (tests / arranque parcial) queda en NullNotifier.
    root.errors.register(make_error_handler(notifier))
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
