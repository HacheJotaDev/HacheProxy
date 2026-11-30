"""Unidades v1.2.0: cliente HProxy real contra la spec oficial + sondeo de
entornos de NOWPayments + precisión monetaria.

El cliente HTTP real se prueba con httpx.MockTransport (sin red): las
respuestas reproducen EXACTAMENTE los esquemas publicados en la spec oficial
del proveedor (https://hproxy.com/api/v1/openapi.json).
"""

from __future__ import annotations

import httpx
import pytest

from app.integrations.hproxy.client import HProxyClient
from app.integrations.hproxy.schemas import (
    HProxyError,
    InsufficientResellerBalance,
    ProviderPriceChanged,
)
from app.money import apply_markup, decimal_to_cents, price_with_fees


def _client(handler) -> HProxyClient:
    """Construye un HProxyClient real con un MockTransport (sin red)."""
    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    import app.integrations.hproxy.client as mod

    saved = mod.httpx.AsyncClient
    mod.httpx.AsyncClient = lambda **kw: original(transport=transport, **kw)
    try:
        return HProxyClient("hp-clave-de-prueba-no-real", "https://hproxy.com/api/v1")
    finally:
        mod.httpx.AsyncClient = saved


def test_parse_producto_campos_oficiales():
    """Spec oficial: min/maxQuantity arriba, botShelf, allowedQuantities, shapes."""
    item = {
        "id": "residential-premium",
        "name": "Residential Premium",
        "family": "residential",
        "unit": "GB",
        "shape": "gateway_gb",
        "state": "active",
        "available": True,
        "botShelf": True,
        "pricingKind": "tier-ladder",
    }
    p = HProxyClient._parse_product(item)
    assert p.bot_shelf is True
    assert p.shape == "per_gb"
    assert p.min_quantity == 1
    assert p.state == "active"
    assert p.available is True

    per_ip = HProxyClient._parse_product({**item, "shape": "addresses", "unit": "IP", "id": "isp-us"})
    assert per_ip.shape == "per_ip"

    pack = HProxyClient._parse_product({**item, "allowedQuantities": [5, 10, 25], "maxQuantity": None})
    assert pack.allowed_quantities == [5, 10, 25]
    assert pack.max_quantity == 25  # se ajusta a los packs reales
    assert pack.min_quantity == 1


async def test_quote_price_respuesta_oficial():
    """GET /price oficial: {amountCents, unitPriceCents, billingType, …}."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/products/residential-premium/price"
        assert request.url.params["quantity"] == "5"
        return httpx.Response(200, json={
            "amountCents": 375, "unitPriceCents": 75, "billingType": "per-gb",
            "currency": "USD", "productId": "residential-premium", "quantity": 5,
        })

    client = _client(handler)
    try:
        q = await client.quote_price("residential-premium", 5)
        assert q.total_cents == 375
        assert q.unit_cents == 75
    finally:
        await client.aclose()


async def test_get_me_sondeo_canonico_con_scopes():
    """GET /me oficial: userId + scopes (la comprobación canónica de clave)."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/me"
        return httpx.Response(200, json={
            "userId": "usr_123", "email": None,
            "scopes": ["buy", "act_as_reseller_customer"],
            "dailySpendCapCents": None,
        })

    client = _client(handler)
    try:
        me = await client.get_me()
        assert me.user_id == "usr_123"
        assert set(me.scopes) >= {"buy", "act_as_reseller_customer"}
    finally:
        await client.aclose()


async def test_grant_credit_already_applied_es_exito_idempotente():
    """409 already_applied (spec): el movimiento YA se aplicó → éxito, no error."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error": "already_applied", "requestId": "grant-HJ-1"})

    client = _client(handler)
    try:
        result = await client.grant_customer_credit(200, "grant-HJ-1", "hpcli-1")
        assert result.get("already_applied") is True
    finally:
        await client.aclose()


async def test_create_order_price_changed_es_error_especifico():
    """409 price_changed (spec): no se cobró nada; error específico para re-cotizar."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error": "price_changed", "amountCents": 500})

    client = _client(handler)
    try:
        with pytest.raises(ProviderPriceChanged):
            await client.create_order(product_id="residential-premium", quantity=5, idempotency_key="k1")
    finally:
        await client.aclose()


async def test_create_order_saldo_insuficiente_familia_402():
    """402 insufficient_balance (código oficial): InsufficientResellerBalance."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": "insufficient_balance"})

    client = _client(handler)
    try:
        with pytest.raises(InsufficientResellerBalance):
            await client.create_order(product_id="residential-premium", quantity=5, idempotency_key="k2")
    finally:
        await client.aclose()


async def test_parse_order_prefiere_chargecents_y_estados_publicos():
    """Respuesta oficial: chargeCents = cargo real; estados públicos del spec."""
    data = {"orderId": "ord_1", "status": "completed", "amountCents": 1000, "chargeCents": 950}
    r = HProxyClient._parse_order(data)
    assert r.total_cents == 950
    assert r.status_is_final is True
    for status in ("refunded", "review", "underpaid"):
        assert HProxyClient._parse_order({"orderId": "o", "status": status, "amountCents": 1}).status == status
    assert HProxyClient._parse_order({"orderId": "o", "status": "processing", "amountCents": 1}).status_is_final is False


async def test_get_me_rechaza_respuesta_sin_userid():
    """Una respuesta sin userId reconocible no se recubre como éxito."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    client = _client(handler)
    try:
        with pytest.raises(HProxyError):
            await client.get_me()
    finally:
        await client.aclose()


# ---------------- precisión monetaria ----------------


def test_apply_markup_redondeo_half_up_al_centimo():
    assert apply_markup(125, 100) == 250
    assert apply_markup(1, 100) == 2
    # 12.5% sobre 0.01 = 0.01125 → HALF_UP al céntimo
    assert apply_markup(100, 12.5) == 113
    assert apply_markup(3, 33) == 4  # 0.03 × 1.33 = 0.0399 → 4 céntimos


def test_price_with_fees_nunca_por_debajo_del_objetivo():
    # 0.5% sobre $100.00 → 100/(1-0.005) = 100.5025… → techo a 10051 céntimos
    assert price_with_fees(10000, 0.5) == 10051
    assert price_with_fees(10000, 0) == 10000
    with pytest.raises(ValueError):
        price_with_fees(10000, 100)


def test_decimal_to_cents_half_up():
    assert decimal_to_cents("0.005") == 1
    assert decimal_to_cents("0.004") == 0
    assert decimal_to_cents("12.34") == 1234
    assert decimal_to_cents(7) == 7  # int ya en céntimos
