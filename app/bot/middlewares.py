"""Middlewares: sesión DB por update, usuario actual y limitador de solicitudes."""

from __future__ import annotations

import time
from collections import defaultdict, deque

from aiogram import BaseMiddleware
from aiogram.filters import BaseFilter

from app.config import Settings
from app.db.models import User
from app.logging_setup import get_logger
from app.services.container import AppContainer
from app.services import users as users_service

logger = get_logger(__name__)


class RateLimitMiddleware(BaseMiddleware):
    """Token-bucket simple por usuario en memoria. Exceso: silencio (anti spam)."""

    def __init__(self, per_minute: int = 30):
        self.per_minute = per_minute
        self._events: dict[int, deque] = defaultdict(lambda: deque(maxlen=per_minute + 5))

    async def __call__(self, handler, event, data):
        tg_user = data.get("event_from_user")
        if tg_user is None:
            return await handler(event, data)
        uid = tg_user.id
        now = time.monotonic()
        q = self._events[uid]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            logger.info("Rate limit alcanzado para usuario %s", uid)
            return None  # descarta silenciosamente
        q.append(now)
        return await handler(event, data)


class DbSessionMiddleware(BaseMiddleware):
    """Abre una sesión por update, inyecta session/bundle y hace commit al final."""

    def __init__(self, container: AppContainer):
        self.container = container

    async def __call__(self, handler, event, data):
        async with self.container.sessionmaker() as session:
            bundle = self.container.bundle(session)
            data["session"] = session
            data["bundle"] = bundle
            data["settings"] = self.container.settings
            try:
                result = await handler(event, data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise


class UserContextMiddleware(BaseMiddleware):
    """Asegura el registro del usuario y lo inyecta en data["user"]."""

    async def __call__(self, handler, event, data):
        session = data.get("session")
        settings: Settings = data.get("settings")
        tg_user = data.get("event_from_user")
        if session is None or settings is None or tg_user is None:
            return await handler(event, data)
        user: User = await users_service.get_or_create(
            session, settings, tg_user.id,
            username=tg_user.username, full_name=tg_user.full_name,
        )
        data["user"] = user
        return await handler(event, data)


class AdminFilter(BaseFilter):
    """Filtro de acceso al panel administrativo (autorización por ID)."""

    async def __call__(self, event, data) -> bool:
        user = data.get("user")
        settings: Settings | None = data.get("settings")
        if user is None or settings is None:
            return False
        return user.role == "admin" or user.telegram_id in settings.admin_id_list
