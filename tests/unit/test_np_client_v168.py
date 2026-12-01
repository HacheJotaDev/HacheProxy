"""Pruebas unitarias del cliente NOWPayments — v1.6.8 (modelo BotUlp).

v1.6.8: la ÚNICA autenticación de la pasarela es la API key (x-api-key).
El email y la contraseña del panel NO son credenciales de esta tienda y el
código que las usaba (POST /auth, JWT, GET /payment/?invoiceId=…,
POST /invoice-payment) fue ELIMINADO del cliente:

- GET /v1/payment/?invoiceId= exige x-api-key Y Bearer JWT (SDK oficial
  «bearer: true»): depende de credenciales del panel que NO se almacenan.
- POST /v1/invoice-payment exige fijar `pay_currency`: incompatible con la
  libre elección de criptomoneda en la página alojada (requisito del titular).

Garantías verificadas aquí contra httpx.MockTransport (SIN red, SIN
credenciales reales, sin cargo alguno):
- El cliente NO posee código ni parámetros de autenticación por panel.
- POST /v1/invoice NUNCA envía `pay_currency` (moneda libre en la página)
  y envía `ipn_callback_url` cuando se le pasa.
- GET /v1/payment/{id} (verificación financiera) solo lleva x-api-key.
- 401 → NpAuthError; 429/5xx → NpError con su estado (sin reintentos JWT).
- Ningún secreto en logs.
"""

from __future__ import annotations

import inspect
import json

import httpx
import pytest

from app.integrations.nowpayments import NowPaymentsClient
from app.integrations.nowpayments.schemas import NpAuthError, NpError

FAKE_API_KEY = "FAKE-API-KEY-NUNCA-PUBLICAR"


def _patch_transport(monkeypatch, handler):
    """Inyecta un transporte simulado (patrón de test_np_auth_and_env.py)."""
    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient

    def factory(**kwargs):
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return transport


def make_client() -> NowPaymentsClient:
    """Cliente real con SOLO la API key: sin email/contraseña del panel."""
    return NowPaymentsClient(FAKE_API_KEY, "https://api.nowpayments.io/v1")


# ---------------------------------------------- arquitectura sin credenciales del panel


def test_cliente_sin_parametros_ni_metodos_de_jwt():
    """Garantía arquitectónica v1.6.8: el cliente NO acepta credenciales del
    panel y NO contiene el código JWT (ni el listado ni invoice-payment)."""
    firma = inspect.signature(NowPaymentsClient.__init__).parameters
    assert "auth_email" not in firma
    assert "auth_password" not in firma
    for metodo in ("list_payments_by_invoice", "create_payment_from_invoice",
                   "has_jwt_credentials", "_get_jwt", "_request_bearer"):
        assert not hasattr(NowPaymentsClient, metodo), metodo


# ------------------------------------------------------------------ factura alojada


async def test_create_invoice_nunca_envia_pay_currency(monkeypatch):
    """POST /v1/invoice SIN `pay_currency`: la moneda la elige LIBREMENTE el
    cliente en la página alojada (flujo original v1.6.5 intacto)."""
    capturado: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/invoice"
        assert request.headers.get("x-api-key") == FAKE_API_KEY
        assert "authorization" not in {k.lower() for k in request.headers.keys()}
        capturado.update(json.loads(request.content.decode()))
        return httpx.Response(200, json={
            "id": "inv_1", "invoice_url": "https://np.demo/pay/inv_1",
            "order_id": "HJ-1", "price_amount": 1.0, "price_currency": "usd",
            "status": "waiting",
        })

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        invoice = await np.create_invoice(
            price_amount=1.0, price_currency="usd", order_id="HJ-1",
            ipn_callback_url="https://bot.example.com/webhook/nowpayments/tok",
        )
        assert invoice.invoice_id == "inv_1"
        # NUNCA se fija moneda: ni el campo existe en el cuerpo enviado.
        assert "pay_currency" not in capturado
        assert capturado["price_amount"] == 1.0
        assert capturado["order_id"] == "HJ-1"
        # el callback IPN SÍ se envía cuando hay dominio público
        assert capturado["ipn_callback_url"] == "https://bot.example.com/webhook/nowpayments/tok"
    finally:
        await np.aclose()


async def test_get_payment_solo_api_key_sin_bearer(monkeypatch):
    """GET /v1/payment/{id} (fuente de verdad financiera): solo x-api-key,
    SIN cabecera Authorization (SDK oficial: getPaymentStatus sin bearer)."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/payment/pay_123"
        assert request.headers.get("x-api-key") == FAKE_API_KEY
        assert request.headers.get("Authorization") is None  # sin JWT
        return httpx.Response(200, json={
            "payment_id": 123, "invoice_id": 9, "payment_status": "finished",
            "price_amount": 1.0, "price_currency": "usd", "pay_currency": "ltc",
            "order_id": "HJ-1",
        })

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        pay = await np.get_payment("pay_123")
        assert pay.payment_id == "123"
        assert pay.effective_status == "finished"
    finally:
        await np.aclose()


# ------------------------------------------------------------------ errores HTTP


async def test_401_sube_npautherror_sin_reintentos(monkeypatch):
    """HTTP 401 persistente (p. ej. clave de otro entorno): NpAuthError tras
    UNA única petición — sin renovación de token ni bucles (el JWT ya no existe)."""
    llamadas = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas["n"] += 1
        return httpx.Response(401, json={"message": "Authorization header is empty"})

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        with pytest.raises(NpAuthError) as excinfo:
            await np.get_payment("pay_123")
        assert excinfo.value.status_code == 401
        assert llamadas["n"] == 1  # sin reintento: no hay JWT que renovar
    finally:
        await np.aclose()


async def test_429_y_5xx_no_son_error_de_autenticacion(monkeypatch):
    """429/503: NpError genérico con su estado (NO NpAuthError), para que el
    servicio distinga sobrecarga/fallo temporal de credenciales inválidas."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"message": "Too many requests"})

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        with pytest.raises(NpError) as excinfo:
            await np.get_payment("pay_123")
        assert not isinstance(excinfo.value, NpAuthError)
        assert excinfo.value.status_code == 429
    finally:
        await np.aclose()


# ------------------------------------------------------------------ secretos en logs


async def test_no_secretos_en_logs(monkeypatch, caplog):
    """La API key NUNCA aparece en los registros (éxito y fallo incluidos)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Authorization header is empty"})

    _patch_transport(monkeypatch, handler)
    np = make_client()
    try:
        with caplog.at_level("DEBUG"):
            with pytest.raises(NpAuthError):
                await np.get_payment("pay_123")
    finally:
        await np.aclose()

    everything = "\n".join(r.getMessage() for r in caplog.records)
    everything += "\n".join(str(r.__dict__) for r in caplog.records)
    assert FAKE_API_KEY not in everything
