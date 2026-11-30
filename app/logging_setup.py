"""Logging estructurado en JSON (una línea por evento) sin dependencias extra.

- Todo a stdout (Docker lo captura y rota).
- Filtro de secretos: nunca se loguean tokens ni claves aunque un mensaje las incluya.
- Nivel configurable con LOG_LEVEL.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        msg = record.getMessage()
        for needle in ("hpx_", "github_pat_", "x-access-token:"):
            if needle in msg:
                msg = msg.replace(needle, "***")
        record.msg = msg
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
            payload["exc"] = self.formatException(record.exc_info)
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
