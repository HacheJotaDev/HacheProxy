"""Notificaciones: alertas a administradores y mensajes a clientes.

NullNotifier: no-op (y colecciona en memoria para pruebas).
TelegramNotifier: envía con aiogram SIN parse_mode (TEXTO PLANO, v1.6.1):
los textos del notificador no llevan etiquetas HTML (una etiqueta sin
renderizar se ve literalmente y, con parse_mode=HTML, un «<» sin escapar en
un error haría fallar el envío y perder la alerta). Se tragan los errores
de red para no romper el flujo financiero por un fallo de Telegram.
"""

from __future__ import annotations

from typing import Protocol

from app.logging_setup import get_logger

logger = get_logger(__name__)


class Notifier(Protocol):
    async def admin_alert(self, text: str) -> None: ...
    async def user_message(self, telegram_id: int, text: str) -> None: ...


class NullNotifier:
    def __init__(self) -> None:
        self.admin_messages: list[str] = []
        self.user_messages: list[tuple[int, str]] = []

    async def admin_alert(self, text: str) -> None:
        self.admin_messages.append(text)
        logger.info("alerta-admin (null): %s", text[:200])

    async def user_message(self, telegram_id: int, text: str) -> None:
        self.user_messages.append((telegram_id, text))


class TelegramNotifier:
    def __init__(self, bot, admin_ids: list[int]):
        self.bot = bot
        self.admin_ids = admin_ids

    async def admin_alert(self, text: str) -> None:
        for admin_id in self.admin_ids:
            try:
                await self.bot.send_message(admin_id, text)
            except Exception as exc:  # pragma: no cover
                logger.warning("No se pudo notificar al admin %s: %s", admin_id, exc)

    async def user_message(self, telegram_id: int, text: str) -> None:
        try:
            await self.bot.send_message(telegram_id, text)
        except Exception as exc:  # pragma: no cover
            logger.warning("No se pudo notificar al usuario %s: %s", telegram_id, exc)
