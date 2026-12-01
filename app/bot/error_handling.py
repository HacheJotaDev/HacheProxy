"""Manejo global de errores del bot (v1.1).

Problema que resuelve: una excepción no capturada dentro de un handler
provocaba que aiogram descartara el update en silencio. El usuario se quedaba
mirando el indicador de carga eterno de un callback y el fallo solo aparecía
en los logs (si alguien los miraba). El supervisor reiniciaba el bot solo si
la tarea completa moría, cosa que no ocurría con una excepción de handler.

Qué hace este módulo:
1. Registra el fallo con traceback completo (el filtro de secretos de
   app.logging_setup redacta tokens antes de escribir).
2. Da SIEMPRE una salida al usuario: toast/alerta en el callback o mensaje
   de error breve si era un comando.
3. Notifica a los administradores por el canal interno (notifier), de modo
   que el texto «el equipo fue notificado» es cierto, no decorativo.
4. Devuelve True para marcar el error como manejado: la tarea de polling
   sigue viva (la estabilidad del proceso no depende de un bug de handler).
"""

from __future__ import annotations

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import ErrorEvent, Update

from app.bot import texts
from app.bot.icons import apagar_iconos, parece_error_de_icono
from app.logging_setup import get_logger
from app.services.notifier import Notifier, NullNotifier

logger = get_logger(__name__)


def make_error_handler(notifier: Notifier | None = None):
    """Construye el manejador de errores. `notifier` opcional (tests/Null)."""
    notifier = notifier or NullNotifier()

    async def on_error(event: ErrorEvent, **data) -> bool:
        update: Update = event.update
        exc = event.exception
        # v1.8.2: si el fallo fue el icono premium de un botón (Bot API 9.4,
        # propietario sin Premium), se apagan para el resto del proceso: la
        # siguiente pantalla sale ya en texto plano, sin volver a fallar.
        if isinstance(exc, TelegramBadRequest) and parece_error_de_icono(exc):
            apagar_iconos()
        logger.error(
            "Error no capturado en un handler del bot: %s: %s",
            type(exc).__name__, exc, exc_info=exc,
        )
        bot = data.get("bot")
        # 1) Salida para el usuario: nunca dejar un callback colgado.
        callback = update.callback_query
        if callback is not None:
            if bot is not None:
                try:
                    await bot.answer_callback_query(
                        callback.id, "⚠️ Error temporal. Intenta de nuevo en unos momentos.", show_alert=False
                    )
                except Exception:  # noqa: BLE001 — ya estamos en el camino de error
                    pass
        else:
            message = update.message or update.edited_message
            if message is not None and bot is not None:
                try:
                    await bot.send_message(message.chat.id, texts.ERROR_GENERIC)
                except Exception:  # noqa: BLE001
                    pass
        # 2) Aviso real a los administradores.
        try:
            await notifier.admin_alert(
                f"⚠️ Error del bot ({type(exc).__name__}): {str(exc)[:200]}"
            )
        except Exception:  # noqa: BLE001
            pass
        return True  # error manejado: el polling continúa

    return on_error
