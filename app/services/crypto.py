"""Cifrado en reposo de información sensible (credenciales entregadas).

Con DATA_ENCRYPTION_KEY (Fernet) las credenciales de proxies se guardan
cifradas en orders.result; sin clave se guardan en claro con advertencia en el
arranque (documentado en SECURITY.md).
"""

from __future__ import annotations

import json

from cryptography.fernet import Fernet, InvalidToken

from app.logging_setup import get_logger

logger = get_logger(__name__)


def generate_key() -> str:
    return Fernet.generate_key().decode()


class SecretBox:
    def __init__(self, key: str | None):
        self._fernet = Fernet(key.encode()) if key else None
        if not key:
            logger.warning("DATA_ENCRYPTION_KEY no configurada: los datos entregados se guardan sin cifrar")

    @property
    def enabled(self) -> bool:
        return self._fernet is not None

    def seal(self, payload: dict) -> dict:
        """Devuelve {"enc": <token>} si hay clave; si no, el dict tal cual."""
        if not self._fernet:
            return payload
        token = self._fernet.encrypt(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        return {"enc": token, "v": 1}

    def unseal(self, value: dict | None) -> dict | None:
        if value is None:
            return None
        if isinstance(value, dict) and value.get("enc"):
            if not self._fernet:
                logger.error("Dato cifrado pero no hay DATA_ENCRYPTION_KEY configurada")
                return None
            try:
                raw = self._fernet.decrypt(str(value["enc"]).encode("ascii"))
                return json.loads(raw.decode("utf-8"))
            except (InvalidToken, ValueError) as exc:
                logger.error("No se pudo descifrar un resultado de pedido: %s", exc)
                return None
        return value
