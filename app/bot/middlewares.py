"""Middlewares: sesión DB por update, usuario actual, limitador y anti doble-clic.

v1.1 — dos mejoras de robustez:
- RateLimitMiddleware responde a los callbacks con un toast en lugar de
  silenciarlos (antes el cliente veía el indicador de carga eterno) y depura
  periódicamente a los usuarios inactivos (su diccionario crecía sin límite,
  relevante en una VPS de 2 GB).
- BusyGuardMiddleware (nuevo): si llega un segundo callback del mismo usuario
  mientras otro se procesa, se responde un aviso y se descarta. Aiogram procesa
  los updates de forma concurrente: sin esta guarda, un doble clic en «Aceptar»
  podía crear dos pedidos con dos facturas (BUG-109).
"""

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

# Purga de usuarios inactivos del limitador: cada N eventos vistos.
_RATELIMIT_PURGE_EVERY = 1000
_RATELIMIT_TTL_SECONDS = 3600


class RateLimitMiddleware(BaseMiddleware):
    """Token-bucket simple por usuario en memoria.

    Exceso: en mensajes se descarta en silencio (anti spam); en callbacks se
    responde un toast de cortesía para no dejar el indicador girando.
    """

    def __init__(self, per_minute: int = 30):
        self.per_minute = per_minute
        self._events: dict[int, deque] = defaultdict(lambda: deque(maxlen=per_minute + 5))
        self._last_seen: dict[int, float] = {}
        self._seen = 0

    def _purge_stale(self) -> None:
        cutoff = time.monotonic() - _RATELIMIT_TTL_SECONDS
        for uid in [u for u, ts in self._last_seen.items() if ts < cutoff]:
            self._events.pop(uid, None)
            self._last_seen.pop(uid, None)

    async def __call__(self, handler, event, data):
        tg_user = data.get("event_from_user")
        if tg_user is None:
            return await handler(event, data)
        uid = tg_user.id
        now = time.monotonic()
        self._seen += 1
        if self._seen % _RATELIMIT_PURGE_EVERY == 0:
            self._purge_stale()
        q = self._events[uid]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            logger.info("Rate limit alcanzado para usuario %s", uid)
            callback = getattr(event, "callback_query", None)
            if callback is not None:
                bot = data.get("bot")
                if bot is not None:
                    try:
                        await bot.answer_callback_query(
                            callback.id, "⏳ Demasiadas solicitudes seguidas; espera unos segundos."
                        )
                    except Exception:  # noqa: BLE001 — nunca romper el ciclo por un toast
                        pass
            return None  # descarta el update
        q.append(now)
        self._last_seen[uid] = now
        return await handler(event, data)


class BusyGuardMiddleware(BaseMiddleware):
    """Anti doble-clic: un solo update en vuelo por usuario.

    Solo aplica a callbacks (las pulsaciones repetidas de botones son la fuente
    real de condiciones de carrera: «Aceptar» dos veces = dos pedidos). Los
    mensajes de texto normales no se bloquean entre sí.
    """

    def __init__(self) -> None:
        self._busy: set[int] = set()

    @property
    def busy_count(self) -> int:
        return len(self._busy)

    async def __call__(self, handler, event, data):
        callback = getattr(event, "callback_query", None)
        if callback is None:
            return await handler(event, data)
        uid = callback.from_user.id
        if uid in self._busy:
            bot = data.get("bot")
            if bot is not None:
                try:
                    await bot.answer_callback_query(callback.id, "⏳ Espera a que termine la operación anterior.")
                except Exception:  # noqa: BLE001 — nunca romper el ciclo por un toast
                    pass
            logger.info("Callback descartado por doble pulsación (usuario %s)", uid)
            return None
        self._busy.add(uid)
        try:
            return await handler(event, data)
        finally:
            self._busy.discard(uid)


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
        settings: Settings | None = data.get("settings")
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
    """Filtro de acceso al panel administrativo (autorización por ID).

    v1.1 (BUG-125, crítico): aiogram 3 invoca los filtros como
    `filter(event, **data)`, pasando por NOMBRE los argumentos que el filtro
    declara. La versión 1.0.x declaraba `__call__(self, event, data)`, así que
    `data` nunca llegaba y el filtro lanzaba TypeError en cuanto Telegram
    evaluaba cualquier botón del panel: el panel administrativo no respondía
    (spinner eterno) aunque las pruebas unitarias pasaban, porque llamaban al
    filtro directamente con dos argumentos posicionales.
    """

    async def __call__(self, event, user=None, settings=None) -> bool:
        if user is None or settings is None:
            return False
        return user.role == "admin" or user.telegram_id in settings.admin_id_list
