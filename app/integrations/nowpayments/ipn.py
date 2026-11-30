"""Validación de firmas IPN de NOWPayments — algoritmo OFICIAL.

Fuente verificada (documentación NOWPayments / HelpCenter "IPN and how to setup"):
1. Ordenar el cuerpo del callback por claves alfabéticamente (recursivo).
2. Serializar a JSON compacto con separadores (',', ':') y claves ordenadas
   (equivalente a JSON.stringify del objeto ordenado).
3. HMAC-SHA512 con el IPN secret como clave.
4. Comparar el hexdigest con el header x-nowpayments-sig (comparación en tiempo
   constante, hmac.compare_digest).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any


def _sort_object(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _sort_object(value[k]) for k in sorted(value.keys())}
    if isinstance(value, list):
        return [_sort_object(v) for v in value]
    return value


def canonical_body(payload: dict) -> str:
    """Serialización canónica idéntica al algoritmo oficial (JSON compacto ordenado)."""
    return json.dumps(_sort_object(payload), separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def compute_ipn_signature(payload: dict, ipn_secret: str) -> str:
    canonical = canonical_body(payload)
    digest = hmac.new(str(ipn_secret).encode("utf-8"), canonical.encode("utf-8"), hashlib.sha512)
    return digest.hexdigest()


def verify_ipn_signature(payload: dict, received_signature: str | None, ipn_secret: str) -> bool:
    if not received_signature or not ipn_secret:
        return False
    expected = compute_ipn_signature(payload, ipn_secret)
    return hmac.compare_digest(expected, str(received_signature).strip().lower())
