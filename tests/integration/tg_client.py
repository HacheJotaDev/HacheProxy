"""Cliente simulado de Telegram para recorrer el bot REAL (dispatcher entero).

No toca la red: una sesión falsa de aiogram responde lo que respondería la API
de Telegram (SendMessage, EditMessageText, AnswerCallbackQuery, SendDocument).
Cada pulsación construye un Update de CallbackQuery contra el mensaje que el
bot envió de verdad, de modo que los handlers, middlewares, FSM y base de datos
se ejecutan exactamente igual que en producción.

Uso (ver test_simulated_client.py):
    client = await tg(env, 111)          # usuario cliente
    admin = await tg(env, 999)           # administrador (ADMIN_IDS=999)
    await client.start()
    await client.press("Comprar")
    assert "Elige una categoría" in client.text()
"""

from __future__ import annotations

import html as _html
import itertools
import re
import time

from aiogram import Bot as RealBot
from aiogram.client.session.base import BaseSession

import aiogram  # noqa: F401  (se parchea aiogram.Bot para inyectar la sesión falsa)

from aiogram.types import Update

from app.main import build_bot


def _strip(raw: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", raw))


def _bot_user() -> dict:
    """getMe completo según la versión de aiogram instalada (campos generados)."""
    from aiogram.types import BotFullInfo

    out = {
        "id": 912345678,
        "is_bot": True,
        "first_name": "HacheProxy",
        "username": "HacheProxyBot",
    }
    for name, field in BotFullInfo.model_fields.items():
        if field.is_required() and name not in out:
            out[name] = False if field.annotation is bool else ""
    return out


BOT_USER = _bot_user()


class FakeSession(BaseSession):
    """Sesión de Telegram simulada: registra llamadas y responde lo mínimo válido."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, object]] = []
        self.answers: list[tuple[str, str, bool]] = []  # (callback_id, texto, show_alert)
        self._message_ids = itertools.count(500)
        self._callback_ids = itertools.count(1)

    async def close(self) -> None:
        return None

    async def stream_content(self, *args, **kwargs):  # pragma: no cover
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        self.calls.append((name, method))
        if name == "AnswerCallbackQuery":
            self.answers.append((method.callback_query_id, method.text or "", bool(method.show_alert)))
            return True
        if name in ("SendMessage", "EditMessageText", "EditMessageReplyMarkup"):
            result = self._message_result(method)
        elif name == "SendDocument":
            result = self._document_result(method)
        else:
            raise AssertionError(f"Llamada no esperada a Telegram: {name}")
        from aiogram.methods.base import Response

        return Response[method.__returning__].model_validate(
            {"ok": True, "result": result}, context={"bot": bot}
        ).result

    def _message_result(self, method) -> dict:
        reply_markup = getattr(method, "reply_markup", None)
        out = {
            "message_id": next(self._message_ids),
            "date": int(time.time()),
            "chat": {"id": method.chat_id, "type": "private", "first_name": "Cliente"},
            "from": BOT_USER,
            "text": getattr(method, "text", None) or "ok",
        }
        if reply_markup is not None:
            out["reply_markup"] = reply_markup.model_dump(exclude_none=True)
        return out

    def _document_result(self, method) -> dict:
        return {
            "message_id": next(self._message_ids),
            "date": int(time.time()),
            "chat": {"id": method.chat_id, "type": "private", "first_name": "Cliente"},
            "from": BOT_USER,
            "document": {"file_id": "fake-file", "file_unique_id": "fake-unique"},
        }

    def next_callback_id(self) -> str:
        return str(next(self._callback_ids))

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]


class TgClient:
    """Un usuario de Telegram pulsando botones contra el dispatcher real."""

    def __init__(self, dp, bot, session: FakeSession, tg_id: int, username: str, first_name: str):
        self.dp = dp
        self.bot = bot
        self.session = session
        self.tg_id = tg_id
        self.me = {
            "id": tg_id, "is_bot": False, "first_name": first_name,
            "username": username, "language_code": "es",
        }
        self.chat = {"id": tg_id, "type": "private", "first_name": first_name}
        self._update_id = itertools.count(10_000)
        self._message_ids = itertools.count(100)
        # Pantalla actual: último mensaje enviado/editado por el bot a este chat.
        self.screen: dict | None = None
        # Historial de todas las pantallas enviadas al usuario.
        self.screens: list[dict] = []

    # ------------------------------------------------------------ updates --

    def _update(self, payload: dict) -> dict:
        return {"update_id": next(self._update_id), **payload}

    def _message_update(self, text: str) -> dict:
        entities = []
        if text.startswith("/"):
            cmd = text.split()[0]
            entities = [{"type": "bot_command", "offset": 0, "length": len(cmd)}]
        return self._update({
            "message": {
                "message_id": next(self._message_ids),
                "date": int(time.time()),
                "chat": self.chat,
                "from": self.me,
                "text": text,
                **({"entities": entities} if entities else {}),
            }
        })

    async def send(self, text: str) -> None:
        await self._feed(self._message_update(text))

    async def _feed(self, payload: dict) -> None:
        update = Update.model_validate(self._update(payload), context={"bot": self.bot})
        await self.dp.feed_update(self.bot, update)

    async def start(self) -> None:
        await self.send("/start")

    # ------------------------------------------------------------ botones --

    def _current_screen_from(self, method) -> dict:
        """Pantalla resultante de un SendMessage/EditMessageText observado."""
        reply_markup = getattr(method, "reply_markup", None)
        out = {
            "message_id": 0,
            "date": int(time.time()),
            "chat": {"id": method.chat_id, "type": "private", "first_name": "Cliente"},
            "from": BOT_USER,
            "text": getattr(method, "text", None) or "",
        }
        if reply_markup is not None:
            out["reply_markup"] = reply_markup.model_dump(exclude_none=True)
        return out

    def buttons(self, screen: dict | None = None) -> list[dict]:
        screen = screen or self.screen or {}
        markup = screen.get("reply_markup") or {}
        return [btn for row in markup.get("inline_keyboard", []) for btn in row]

    def find_button(self, needle: str) -> dict:
        matches = [b for b in self.buttons() if needle.lower() in (b.get("text") or "").lower()]
        assert matches, (
            f"No hay ningún botón que contenga «{needle}» en la pantalla actual.\n"
            f"Botones: {[b.get('text') for b in self.buttons()]}\n"
            f"Pantalla: {self.text()[:400]}"
        )
        return matches[0]

    def has_button(self, needle: str) -> bool:
        return any(needle.lower() in (b.get("text") or "").lower() for b in self.buttons())

    async def press(self, needle: str) -> None:
        button = self.find_button(needle)
        assert button.get("callback_data"), f"El botón «{needle}» no es pulsable: {button}"
        await self.press_data(button["callback_data"])

    async def press_step(self, texto: str, emoji: str) -> None:
        """v1.8.2: pulsa un stepper cuyo signo (➕/➖) viaja como ICONO premium.

        Con los iconos premium (Bot API 9.4) la etiqueta queda en texto limpio
        («$0.10», «10%»), así que el mismo texto existe en la fila de resta y
        en la de suma: hay que buscar por etiqueta + icon_custom_emoji_id.
        """
        from app.bot.emojis import EMOJIS

        matches = [
            b for b in self.buttons()
            if b.get("text") == texto
            and (b.get("icon_custom_emoji_id") or "") == EMOJIS[emoji]
        ]
        assert matches, (
            f"No hay ningún botón «{emoji} {texto}» (etiqueta+icono) en la pantalla actual.\n"
            f"Botones: {[b.get('text') for b in self.buttons()]}"
        )
        await self.press_data(matches[0]["callback_data"])

    async def press_data(self, data: str) -> None:
        message = self.screen or {
            "message_id": 1, "date": int(time.time()),
            "chat": self.chat, "from": BOT_USER, "text": "(sin pantalla)",
        }
        await self._feed({
            "callback_query": {
                "id": self.session.next_callback_id(),
                "from": self.me,
                "message": message,
                "chat_instance": "private",
                "data": data,
            }
        })

    # ------------------------------------------------------------ lectura --

    def text(self) -> str:
        """Texto visible de la pantalla actual (etiquetas HTML fuera)."""
        raw = (self.screen or {}).get("text") or ""
        return _html.unescape(re.sub(r"<[^>]+>", "", raw))

    def raw_text(self) -> str:
        return (self.screen or {}).get("text") or ""

    def visible(self, fragment: str) -> bool:
        """¿El fragmento aparece en alguna de las pantallas enviadas?"""
        return any(fragment in _strip((sc.get("text") or "")) for sc in self.screens)

    def last_answer(self) -> tuple[str, str, bool] | None:
        return self.session.answers[-1] if self.session.answers else None

    def answers_with(self, fragment: str) -> bool:
        return any(fragment in (a[1] or "") for a in self.session.answers)


async def make_client(env, monkeypatch, tg_id: int, *, username: str | None = None,
                      first_name: str = "Cliente"):
    """Construye un TgClient: parchea aiogram.Bot con la sesión falsa y monta
    el dispatcher REAL (middlewares + routers + manejador de errores)."""
    env.settings.bot_token = "123456789:AAFakeTokenForSimulatedClient000000"
    session = FakeSession()

    def factory(token, **kwargs):
        return RealBot(token, session=session, **kwargs)

    monkeypatch.setattr(aiogram, "Bot", factory)
    bot, dp = build_bot(env.container)
    client = TgClient(dp, bot, session, tg_id, username or f"user{tg_id}", first_name)

    # Seguimiento de pantalla: la sesión registra cada método; el cliente marca
    # su pantalla actual al observar las llamadas.
    original_request = session.make_request

    async def tracking_request(bot_, method, timeout=None):
        name = type(method).__name__
        result = await original_request(bot_, method, timeout)
        if name in ("SendMessage", "EditMessageText"):
            client.screen = client._current_screen_from(method)
            client.screens.append(client.screen)
        return result

    session.make_request = tracking_request  # type: ignore[method-assign]
    return client
