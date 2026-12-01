"""Pruebas unitarias de los middlewares de protección (v1.1).

- BusyGuardMiddleware: el anti doble-clic descarta el segundo callback del
  mismo usuario mientras otro se procesa (BUG-109) y no bloquea mensajes.
- RateLimitMiddleware: responde un toast a los callbacks en exceso (antes:
  spinner eterno) y depura a los usuarios inactivos (memoria acotada en VPS).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.bot import middlewares


class _Bot:
    """Bot falso que registra las respuestas de callback sin red."""

    def __init__(self):
        self.answered: list[str] = []

    async def answer_callback_query(self, callback_id, text=None, show_alert=False):
        self.answered.append(text or "")


class _Update:
    """Update simulado: solo necesita callback_query/from_user."""

    def __init__(self, user_id: int, with_callback: bool = True):
        self.callback_query = (
            SimpleNamespace(id="cb1", from_user=SimpleNamespace(id=user_id))
            if with_callback else None
        )


def _data(user_id: int, bot: _Bot) -> dict:
    return {
        "bot": bot,
        "event_from_user": SimpleNamespace(id=user_id),
    }


async def test_busy_guard_descarta_segundo_callback_concurrente():
    guard = middlewares.BusyGuardMiddleware()
    bot = _Bot()
    release = asyncio.Event()
    ran = []

    async def slow_handler(event, data):
        await release.wait()
        ran.append("first")
        return "ok"

    first = asyncio.create_task(guard(slow_handler, _Update(7), _data(7, bot)))
    await asyncio.sleep(0.01)  # el primero queda bloqueado dentro del handler
    second = await guard(slow_handler, _Update(7), _data(7, bot))
    assert second is None  # descartado con toast
    assert any("Espera" in a for a in bot.answered)
    assert guard.busy_count == 1

    release.set()
    assert await first == "ok"
    assert ran == ["first"]
    assert guard.busy_count == 0  # liberado al terminar


async def test_busy_guard_no_bloquea_mensajes():
    guard = middlewares.BusyGuardMiddleware()
    bot = _Bot()
    release = asyncio.Event()

    async def slow_handler(event, data):
        await release.wait()
        return "ok"

    first = asyncio.create_task(guard(slow_handler, _Update(7, with_callback=False), _data(7, bot)))
    await asyncio.sleep(0.01)
    # Un MENSAJE del mismo usuario durante el procesamiento no se descarta:
    # se procesa en paralelo (sin toast de espera).
    second = asyncio.create_task(guard(slow_handler, _Update(7, with_callback=False), _data(7, bot)))
    await asyncio.sleep(0.01)
    assert not second.done()
    release.set()
    assert await first == "ok"
    assert await second == "ok"
    assert bot.answered == []


async def test_busy_guard_usuarios_distintos_no_interfieren():
    guard = middlewares.BusyGuardMiddleware()
    bot = _Bot()
    release = asyncio.Event()

    async def slow_handler(event, data):
        await release.wait()
        return "ok"

    first = asyncio.create_task(guard(slow_handler, _Update(7), _data(7, bot)))
    await asyncio.sleep(0.01)
    other = asyncio.create_task(guard(slow_handler, _Update(8), _data(8, bot)))
    release.set()
    assert await first == "ok"
    assert await other == "ok"
    assert bot.answered == []


async def test_rate_limit_responde_toast_en_callbacks():
    rl = middlewares.RateLimitMiddleware(per_minute=3)
    bot = _Bot()

    async def handler(event, data):
        return "ok"

    for _ in range(3):
        assert await rl(handler, _Update(9), _data(9, bot)) == "ok"
    # Cuarto callback: descartado, con toast para el usuario
    assert await rl(handler, _Update(9), _data(9, bot)) is None
    assert any("Demasiadas solicitudes" in a for a in bot.answered)


async def test_rate_limit_mensajes_en_exceso_silenciosos():
    rl = middlewares.RateLimitMiddleware(per_minute=2)
    bot = _Bot()

    async def handler(event, data):
        return "ok"

    assert await rl(handler, _Update(9, with_callback=False), _data(9, bot)) == "ok"
    assert await rl(handler, _Update(9, with_callback=False), _data(9, bot)) == "ok"
    assert await rl(handler, _Update(9, with_callback=False), _data(9, bot)) is None
    assert bot.answered == []  # mensajes: silencio (anti spam)


async def test_rate_limit_depura_usuarios_inactivos():
    rl = middlewares.RateLimitMiddleware(per_minute=5)

    async def handler(event, data):
        return "ok"

    # Un usuario antiguo con eventos vencidos…
    rl._events[42].append(middlewares.time.monotonic() - 7200)
    rl._last_seen[42] = middlewares.time.monotonic() - 7200
    assert 42 in rl._events
    rl._purge_stale()
    assert 42 not in rl._events and 42 not in rl._last_seen
