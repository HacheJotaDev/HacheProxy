"""Pruebas de la firma IPN de NOWPayments (algoritmo oficial)."""

import hashlib
import hmac
import json

from app.integrations.nowpayments.ipn import canonical_body, compute_ipn_signature, verify_ipn_signature

SECRET = "mi-ipn-secret"


def _official_reference(payload: dict, secret: str) -> str:
    """Implementación de referencia independiente (Node/PHP equivalent).

    Ordenar claves recursivamente + JSON.stringify + HMAC-SHA512.
    """
    def sort_obj(obj):
        if isinstance(obj, dict):
            return {k: sort_obj(obj[k]) for k in sorted(obj.keys())}
        if isinstance(obj, list):
            return [sort_obj(v) for v in obj]
        return obj

    body = json.dumps(sort_obj(payload), separators=(",", ":"), sort_keys=True)
    return hmac.new(secret.encode(), body.encode(), hashlib.sha512).hexdigest()


def test_signature_matches_official_reference():
    payload = {
        "payment_id": 123456,
        "payment_status": "finished",
        "pay_address": "0xABC",
        "invoice_id": 987654,
        "actually_paid": 100.0,
        "pay_currency": "btc",
        "nested": {"b": 1, "a": 2},
    }
    ours = compute_ipn_signature(payload, SECRET)
    reference = _official_reference(payload, SECRET)
    assert ours == reference
    assert verify_ipn_signature(payload, reference, SECRET) is True


def test_signature_rejects_tampering():
    payload = {"invoice_id": "i1", "payment_status": "finished", "price_amount": 10.0}
    sig = compute_ipn_signature(payload, SECRET)
    tampered = {**payload, "price_amount": 9999.0}
    assert verify_ipn_signature(tampered, sig, SECRET) is False


def test_signature_rejects_wrong_secret_and_missing():
    payload = {"invoice_id": "i1", "payment_status": "waiting"}
    sig = compute_ipn_signature(payload, SECRET)
    assert verify_ipn_signature(payload, sig, "otro-secreto") is False
    assert verify_ipn_signature(payload, None, SECRET) is False
    assert verify_ipn_signature(payload, "", SECRET) is False


def test_canonical_body_sorted_and_compact():
    body = canonical_body({"b": 1, "a": {"d": 2, "c": 3}})
    assert body == '{"a":{"c":3,"d":2},"b":1}'
