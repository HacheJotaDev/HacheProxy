"""Pruebas del ciclo de vida del bot de Telegram (v1.0.2, BUG-003).

Requisitos de validación cubiertos aquí:
- "Ejecutar pruebas de inicialización de Telegram con un cliente simulado".
- "Verificar el registro de routers y middlewares".
- "Realizar pruebas de /start con actualizaciones simuladas".
- "Simular excepciones de las tareas asíncronas" (fallo de get_me bajo supervisor).

El cliente simulado es un BaseSession propio: no toca la red, responde lo que
la API de Telegram respondería (getMe, getUpdates, sendMessage, setWebhook).
"""

from __future__ import annotations

import asyncio
import logging
import time

import pytest
from aiogram import Bot as RealBot
from aiogram import Router
from aiogram.client.session.base import BaseSession

import aiogram  # noqa: F401  (se parchea aiogram.Bot para inyectar la sesión falsa)

from app.main import build_bot, run_bot
from app.services.supervisor import TaskSupervisor

TOKEN = "123456789:AAFakeTokenForLifecycleTest000000000"
ADMIN_TG_ID = 1000000001

def make_bot_user() -> dict:
    """Respuesta de getMe completa según la versión de aiogram instalada.

    Desde la serie 3.30 GetMe devuelve BotFullInfo (Bot API 9.x) con muchos
    campos booleanos obligatorios; se generan desde el propio modelo para que
    la prueba no se rompa si aiogram añade campos nuevos.
    """
    from aiogram.types import BotFullInfo

    out: dict = {
        "id": 912345678,
        "is_bot": True,
        "first_name": "HacheProxy",
        "username": "HacheProxyBot",
    }
    for name, field in BotFullInfo.model_fields.items():
        if field.is_required() and name not in out:
            out[name] = False if field.annotation is bool else ""
    return out


BOT_USER = make_bot_user()

START_UPDATE = {
    "update_id": 41,
    "message": {
        "message_id": 100,
        "date": int(time.time()),
        "chat": {"id": ADMIN_TG_ID, "type": "private", "first_name": "Hache"},
        "from": {
            "id": ADMIN_TG_ID,
            "is_bot": False,
            "first_name": "Hache",
            "username": "admin_test",
            "language_code": "es",
        },
        "text": "/start",
        "entities": [{"type": "bot_command", "offset": 0, "length": 6}],
    },
}


class FakeAPISession(BaseSession):
    """Sesión de Telegram simulada: registra llamadas y devuelve respuestas fijas."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, object]] = []
        self.canned: dict[str, object] = {}
        self.get_updates_calls = 0

    async def close(self) -> None:
        return None

    async def stream_content(self, *args, **kwargs):  # pragma: no cover
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        self.calls.append((name, method))
        handler = self.canned.get(name)
        if handler is None:
            raise AssertionError(f"Llamada no esperada a Telegram: {name}")
        if asyncio.iscoroutinefunction(handler):
            data = await handler(method)
        elif callable(handler):
            data = handler(method)
        else:
            data = handler
        # Conversión idéntica a la de AiohttpSession.check_response: el resultado
        # crudo se valida como Response[__returning__] para devolver el modelo.
        from aiogram.methods.base import Response

        response = Response[method.__returning__].model_validate(
            {"ok": True, "result": data}, context={"bot": bot}
        )
        return response.result

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]


def make_message_response(method) -> dict:
    chat_id = method.chat_id
    return {
        "message_id": 101,
        "date": int(time.time()),
        "chat": {"id": chat_id, "type": "private", "first_name": "Hache"},
        "from": BOT_USER,
        "text": "ok",
    }


@pytest.fixture
def fake_telegram(monkeypatch):
    """Inyecta FakeAPISession dentro del Bot que construye run_bot/build_bot."""

    def _install(session: FakeAPISession) -> FakeAPISession:
        def factory(token, **kwargs):
            return RealBot(token, session=session, **kwargs)

        monkeypatch.setattr(aiogram, "Bot", factory)
        return session

    return _install


async def wait_until(predicate, timeout: float = 10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return False


# ---------------------------------------------------------------- cableado --


async def test_build_bot_registra_routers_y_middlewares(env):
    env.settings.bot_token = TOKEN
    bot, dp = build_bot(env.container)

    # Routers: root con los 6 módulos de handlers en orden estable
    assert len(dp.sub_routers) == 1 and isinstance(dp.sub_routers[0], Router)
    root = dp.sub_routers[0]
    assert root.name == "root"
    assert [r.name for r in root.sub_routers] == [
        "start", "purchase", "products", "billing", "admin", "admin_ops",
    ]

    # Middlewares sobre el observador de update (aiogram 3.34: listas públicas):
    outer = [type(m).__name__ for m in dp.update.outer_middleware]
    inner = [type(m).__name__ for m in dp.update.middleware]
    assert outer.count("DbSessionMiddleware") == 1, outer
    assert outer.count("RateLimitMiddleware") == 1, outer
    assert inner.count("UserContextMiddleware") == 1, inner

    await bot.session.close()


# ------------------------------------------------------- inicialización TG --


async def test_run_bot_long_polling_con_cliente_simulado(env, fake_telegram, caplog):
    """Inicialización completa: get_me real (simulado) → polling → /start."""
    caplog.set_level(logging.INFO)
    env.settings.bot_token = TOKEN
    env.settings.admin_ids = str(ADMIN_TG_ID)

    session = fake_telegram(FakeAPISession())
    session.canned["GetMe"] = BOT_USER
    session.canned["SendMessage"] = make_message_response

    async def get_updates(method):
        session.get_updates_calls += 1
        if session.get_updates_calls == 1:
            return [START_UPDATE]
        await asyncio.sleep(0.2)  # ritmo suave para el bucle de polling
        return []

    session.canned["GetUpdates"] = get_updates

    task = asyncio.create_task(run_bot(env.container))
    try:
        assert await wait_until(
            lambda: "SendMessage" in session.names()
        ), "el bot no respondió al /start simulado"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    names = session.names()
    assert "GetMe" in names, "run_bot debe autenticarse contra Telegram antes de prometer polling"
    assert "GetUpdates" in names
    assert "SendMessage" in names

    # Estado publicado para /health (BUG-004)
    assert env.container.component_state["bot"]["status"] == "running"

    # Logs clave que NO aparecían en la VPS con BUG-003
    msgs = [r.message for r in caplog.records]
    assert any("Bot en modo long polling" in m for m in msgs), msgs
    assert any("Bot autenticado como @HacheProxyBot" in m for m in msgs), msgs

    # Respuesta del /start: menú principal con texto de bienvenida.
    # v1.3.0: la bienvenida ya no menciona simuladores — el arranque comercial
    # solo es posible con el proveedor real (main.require_live_integrations).
    send = next(m for n, m in session.calls if n == "SendMessage")
    assert send.chat_id == ADMIN_TG_ID
    # v1.6.3: la bienvenida saluda por nombre y va en estilo caja.
    # v1.7.0: la bienvenida viaja con EMOJIS PREMIUM (tg-emoji); sin el
    # marcado, el texto sigue empezando por el saludo.
    # v1.8.1: «🌐» también es premium ya (2.ª tanda del propietario).
    import re as _re

    assert _re.sub(r"<[^>]+>", "", send.text).startswith("👋 Hola")
    assert "╭───✦" in send.text
    assert 'tg-emoji emoji-id="5879585266426973039"' in send.text  # 🌐 premium
    assert "HacheProxy" in send.text
    assert send.reply_markup is not None


async def test_run_bot_sin_token_queda_disabled(env, caplog):
    env.settings.bot_token = ""
    await run_bot(env.container)
    assert env.container.component_state["bot"]["status"] == "disabled"
    assert any("BOT_TOKEN vacío" in r.message for r in caplog.records)


async def test_run_bot_webhook_con_cliente_simulado(env, fake_telegram, caplog):
    caplog.set_level(logging.INFO)
    env.settings.bot_token = TOKEN
    env.settings.bot_webhook_enabled = True
    env.settings.public_base_url = "https://bot.example.com"
    env.settings.bot_webhook_secret = "secreto-webhook"

    session = fake_telegram(FakeAPISession())
    session.canned["SetWebhook"] = True
    session.canned["DeleteWebhook"] = True

    task = asyncio.create_task(run_bot(env.container))
    assert await wait_until(lambda: "SetWebhook" in session.names())
    env.container.stop_event.set()  # señal de parada
    await asyncio.wait_for(task, timeout=5)

    set_webhook = next(m for n, m in session.calls if n == "SetWebhook")
    assert set_webhook.url == "https://bot.example.com/webhook/telegram"
    assert set_webhook.secret_token == "secreto-webhook"
    assert "DeleteWebhook" in session.names()
    assert env.container.component_state["bot"]["status"] == "running"
    assert any("Bot en modo webhook" in r.message for r in caplog.records)


# ----------------------------------------------- excepciones bajo supervisor --


async def test_fallo_de_get_me_se_registra_y_reinicia(env, fake_telegram, caplog):
    """Regresión BUG-003: una excepción del bot ya no muere en silencio."""
    env.settings.bot_token = TOKEN

    session = fake_telegram(FakeAPISession())

    async def get_me_falla(method):
        raise RuntimeError("telegram-down-simulado")

    session.canned["GetMe"] = get_me_falla

    sup = TaskSupervisor(env.container, env.container.stop_event, restart_delays=(0.05, 0.1))
    caplog.set_level(logging.ERROR)
    sup.spawn("bot", lambda: run_bot(env.container), restart=True)

    assert await wait_until(
        lambda: env.container.component_state.get("bot", {}).get("restarts", 0) >= 2
    ), "el supervisor no reinició el bot tras el fallo de get_me"

    state = env.container.component_state["bot"]
    assert state["last_error"].startswith("RuntimeError")
    assert "telegram-down-simulado" in state["last_error"]
    assert any("telegram-down-simulado" in r.message for r in caplog.records), \
        "la excepción debe quedar registrada en los logs"

    await sup.shutdown()
    assert env.container.component_state["bot"]["status"] == "stopped"
