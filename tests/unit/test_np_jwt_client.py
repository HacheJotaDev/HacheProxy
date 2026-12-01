"""Pruebas unitarias del cliente NOWPayments — JWT de GET /payment/ (v1.6.6, BUG-01).

Causa raíz del incidente real: GET /v1/payment/?invoiceId=… exige x-api-key Y
Bearer JWT (POST /v1/auth con email+password del panel; token de ~5 min).
Sin JWT la API real responde 401 «Authorization header is empty (Bearer
JWTtoken is required)» y el botón «Ya pagué» nunca podía descubrir el pago.

Verificado contra la documentación oficial (colección Postman oficial y SDK
Node.js oficial github.com/NowPaymentsIO/nowpayments-sdk-nodejs):
- listPayments → bearer: true (x-api-key + JWT).
- getPaymentStatus (GET /v1/payment/{id}) → solo x-api-key.
- «JWT tokens expire in 5 minutes» → TTL conservador + renovación.
- Ante 401: renovar el token y reintentar UNA vez (sin bucles).

Todo contra httpx.MockTransport: SIN red, SIN credenciales reales y sin
ningún cargo o compra real.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time

import httpx
import pytest

from app.integrations.nowpayments import NowPaymentsClient
from app.integrations.nowpayments.schemas import NpAuthError, NpError

FAKE_EMAIL = "panel-ejemplo@example.invalid"
FAKE_PASSWORD = "CLAVE-PANEL-NUNCA-PUBLICAR"
FAKE_API_KEY = "FAKE-API-KEY-NUNCA-PUBLICAR"


def _fake_jwt(exp_epoch: float | None = None) -> str:
    """JWT firmable NO válido (solo estructura) con exp controlada."""
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS512", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload_body = {"sub": "panel", "iat": int(time.time())}
    if exp_epoch is not None:
        payload_body["exp"] = int(exp_epoch)
    payload = base64.urlsafe_b64encode(json.dumps(payload_body).encode()).decode().rstrip("=")
    return f"{header}.{payload}.firma-no-verificada"


def _patch_transport(monkeypatch, handler):
    """Inyecta un transporte simulado (patrón de test_np_auth_and_env.py)."""
    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient

    def factory(**kwargs):
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return transport


def make_client(*, email: str = FAKE_EMAIL, password: str = FAKE_PASSWORD,
                skew: float = 30.0, ttl: float = 240.0) -> NowPaymentsClient:
    return NowPaymentsClient(
        FAKE_API_KEY,
        "https://api.nowpayments.io/v1",
        auth_email=email,
        auth_password=password,
        jwt_refresh_skew_seconds=skew,
        jwt_fallback_ttl_seconds=ttl,
    )


def invoice_page(rows: list[dict]) -> dict:
    return {"data": rows, "pagesCount": 1, "total": len(rows)}


PAYMENT_ROW = {
    "payment_id": "pay_123",
    "invoice_id": "inv_9",
    "payment_status": "finished",
    "price_amount": 1.0,
    "price_currency": "usd",
    "pay_amount": 0.02283519,
    "pay_currency": "ltc",
    "actually_paid": 0.02273519,
    "outcome_amount": 0.97212,
    "outcome_currency": "usdt",
    "order_id": "HJ-TEST-1",
}


# ---------------------------------------------------------------- caso 1

async def test_descubrimiento_con_jwt_valido_y_reutilizacion(monkeypatch):
    """Caso 1 — Descubrimiento con autenticación válida: POST /auth una vez,
    Bearer + x-api-key en GET /payment/, token REUTILIZADO en la 2ª llamada."""
    auth_calls = {"n": 0}
    bearer_seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            auth_calls["n"] += 1
            body = json.loads(request.content.decode())
            assert body["email"] == FAKE_EMAIL
            return httpx.Response(200, json={"token": _fake_jwt(exp_epoch=time.time() + 300)})
        if request.url.path == "/v1/payment/":
            bearer_seen.append(request.headers.get("Authorization"))
            assert request.headers.get("x-api-key") == FAKE_API_KEY
            assert request.url.params.get("invoiceId") == "inv_9"
            return httpx.Response(200, json=invoice_page([PAYMENT_ROW]))
        return httpx.Response(404, json={"message": "unexpected"})

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        first = await np.list_payments_by_invoice("inv_9")
        second = await np.list_payments_by_invoice("inv_9")
        assert len(first) == 1 and first[0].payment_id == "pay_123"
        assert len(second) == 1
        assert auth_calls["n"] == 1  # el token se REUTILIZA mientras sea válido
        assert bearer_seen and all(b and b.startswith("Bearer ") for b in bearer_seen)
        assert len({b for b in bearer_seen}) == 1  # mismo token en ambas llamadas
    finally:
        await np.aclose()


# ---------------------------------------------------------------- caso 3

async def test_jwt_expirado_se_renova_automaticamente(monkeypatch):
    """Caso 3 — JWT expirado: la siguiente llamada obtiene uno nuevo (1 POST /auth
    por renovación, sin errores visibles para el servicio)."""
    auth_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            auth_calls["n"] += 1
            # exp +40 s y skew 60 s → el token se considera CADUCADO de inmediato
            return httpx.Response(200, json={"token": _fake_jwt(exp_epoch=time.time() + 40)})
        if request.url.path == "/v1/payment/":
            return httpx.Response(200, json=invoice_page([PAYMENT_ROW]))
        return httpx.Response(404)

    _patch_transport(monkeypatch, handler)
    np = make_client(skew=60.0)
    try:
        await np.list_payments_by_invoice("inv_9")
        await np.list_payments_by_invoice("inv_9")
        assert auth_calls["n"] == 2  # renovación controlada por expiración
    finally:
        await np.aclose()


async def test_401_en_bearer_renovar_y_reintentar_una_vez(monkeypatch):
    """Caso 3 — un 401 del endpoint (token revocado a mitad de sesión) dispara
    UNA renovación y UN reintento: la llamada termina bien."""
    state = {"first": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            return httpx.Response(200, json={"token": _fake_jwt(exp_epoch=time.time() + 300)})
        if request.url.path == "/v1/payment/":
            if state["first"]:
                state["first"] = False
                return httpx.Response(401, json={"message": "Bearer JWTtoken is required"})
            return httpx.Response(200, json=invoice_page([PAYMENT_ROW]))
        return httpx.Response(404)

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        rows = await np.list_payments_by_invoice("inv_9")
        assert len(rows) == 1
        assert state["first"] is False  # hubo reintento tras renovar
    finally:
        await np.aclose()


# ---------------------------------------------------------------- caso 4

async def test_401_persistente_sube_npautherror_sin_bucle(monkeypatch):
    """Caso 4 — HTTP 401 persistente (credenciales del panel inválidas): la
    llamada sube como NpAuthError tras UNA renovación, sin bucle infinito."""
    auth_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            auth_calls["n"] += 1
            return httpx.Response(200, json={"token": _fake_jwt(exp_epoch=time.time() + 300)})
        if request.url.path == "/v1/payment/":
            return httpx.Response(401, json={"message": "Authorization header is empty"})
        return httpx.Response(404)

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        with pytest.raises(NpAuthError) as excinfo:
            await np.list_payments_by_invoice("inv_9")
        assert excinfo.value.status_code == 401
        assert "Authorization header is empty" in str(excinfo.value)
        assert auth_calls["n"] == 2  # 1 inicial + 1 renovación: SIN bucle infinito
    finally:
        await np.aclose()


# ---------------------------------------------------------------- caso 5

async def test_sin_credenciales_diagnostico_claro_sin_llamar_a_auth(monkeypatch):
    """Caso 5 — Ausencia de credenciales: NpAuthError que nombra las variables
    de entorno exactas, sin disparar ninguna petición."""
    called = {"http": False}

    def handler(request: httpx.Request) -> httpx.Response:
        called["http"] = True
        return httpx.Response(500)

    _patch_transport(monkeypatch, handler)
    np = make_client(email="", password="")
    try:
        with pytest.raises(NpAuthError) as excinfo:
            await np.list_payments_by_invoice("inv_9")
        assert "NOWPAYMENTS_AUTH_EMAIL" in str(excinfo.value)
        assert "NOWPAYMENTS_AUTH_PASSWORD" in str(excinfo.value)
        assert np.has_jwt_credentials is False
        assert called["http"] is False  # sin credenciales no hay petición
    finally:
        await np.aclose()


# ---------------------------------------------------------------- caso 6

async def test_429_y_5xx_no_son_error_de_autenticacion(monkeypatch):
    """Caso 6 — HTTP 429 y errores temporales: NpError genérico con su status
    (NO NpAuthError), para que el servicio distinga sobrecarga de credenciales."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            return httpx.Response(200, json={"token": _fake_jwt(exp_epoch=time.time() + 300)})
        return httpx.Response(429, json={"message": "Too many requests"})

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        with pytest.raises(NpError) as excinfo:
            await np.list_payments_by_invoice("inv_9")
        assert not isinstance(excinfo.value, NpAuthError)
        assert excinfo.value.status_code == 429
    finally:
        await np.aclose()


async def test_get_payment_no_requiere_jwt_según_sdk_oficial(monkeypatch):
    """GET /v1/payment/{id} NO lleva Bearer (SDK oficial: solo x-api-key)."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/payment/pay_123"
        assert request.headers.get("x-api-key") == FAKE_API_KEY
        assert request.headers.get("Authorization") is None  # sin JWT
        return httpx.Response(200, json=PAYMENT_ROW)

    _patch_transport(monkeypatch, handler)
    np = make_client(email="", password="")  # sin credenciales JWT: no debe necesitarlas
    try:
        pay = await np.get_payment("pay_123")
        assert pay.payment_id == "pay_123"
    finally:
        await np.aclose()


# ---------------------------------------------------------------- caso 15 (parcial)

async def test_concurrencia_autentica_una_sola_vez(monkeypatch):
    """Caso 15 — verificaciones concurrentes: el Lock serializa POST /auth
    (una única petición en vuelo) y todas las llamadas comparten el token."""
    auth_calls = {"n": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            auth_calls["n"] += 1
            await asyncio.sleep(0.05)  # fuerza solapamiento de autenticaciones
            return httpx.Response(200, json={"token": _fake_jwt(exp_epoch=time.time() + 300)})
        if request.url.path == "/v1/payment/":
            return httpx.Response(200, json=invoice_page([PAYMENT_ROW]))
        return httpx.Response(404)

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        results = await asyncio.gather(
            *[np.list_payments_by_invoice("inv_9") for _ in range(5)]
        )
        assert all(len(r) == 1 for r in results)
        assert auth_calls["n"] == 1  # una sola autenticación para 5 llamadas
    finally:
        await np.aclose()


# ---------------------------------------------------------------- caso 16

async def test_no_secretos_en_logs(monkeypatch, caplog):
    """Caso 16 — ausencia de secretos en logs: ni el token ni la contraseña del
    panel aparecen en ningún registro (éxito y fallo incluidos)."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth":
            return httpx.Response(200, json={"token": _fake_jwt(exp_epoch=time.time() + 300)})
        return httpx.Response(401, json={"message": "Authorization header is empty"})

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        with caplog.at_level("DEBUG"):
            with pytest.raises(NpAuthError):
                await np.list_payments_by_invoice("inv_9")
            # y una autenticación limpia tampoco registra el token
            token = await np._get_jwt(force_refresh=True)
            assert token
    finally:
        await np.aclose()

    everything = "\n".join(r.getMessage() for r in caplog.records)
    everything += "\n".join(str(r.__dict__) for r in caplog.records)
    assert FAKE_PASSWORD not in everything
    assert token not in everything
    assert FAKE_API_KEY not in everything
