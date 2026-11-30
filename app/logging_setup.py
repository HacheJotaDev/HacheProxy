"""Logging estructurado en JSON (una línea por evento) sin dependencias extra.

- Todo a stdout (Docker lo captura y rota).
- Filtro de secretos: nunca se loguean tokens ni claves aunque un mensaje las
  incluya (v1.0.2: además de los prefijos conocidos, redacta cualquier token
  de bot de Telegram por su forma `\\d+:<secreto>`).
- Nivel configurable con LOG_LEVEL.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone

# Formato oficial de token de bot de Telegram: <id numérico>:<cadena larga>.
_BOT_TOKEN_RE = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{25,}\b")
# Prefijos de secretos conocidos del proyecto.
_SECRET_NEEDLES = ("hpx_", "github_pat_", "x-access-token:")


def redact_text(text: str) -> str:
    """Devuelve `text` con los secretos redactados (también útil fuera de logs)."""
    msg = str(text)
    for needle in _SECRET_NEEDLES:
        if needle in msg:
            msg = msg.replace(needle, "***")
    return _BOT_TOKEN_RE.sub("***", msg)


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        record.msg = redact_text(record.getMessage())
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            # El traceback también puede contener secretos (p. ej. un token en
            # el mensaje de una excepción); se redacta igual que el mensaje.
            payload["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(SecretFilter())
    root.handlers[:] = [handler]

    # Ruido de terceros a nivel WARNING
    for noisy in ("aiogram.event", "httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
