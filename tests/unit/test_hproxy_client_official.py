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
    CustomerCreditInsufficient,
    HProxyError,
    InsufficientResellerBalance,
    ProviderPriceChanged,
    RateLimitedError,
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


async def test_parse_order_amountcents_oficial_y_estados_publicos():
    """v1.6.10 (contrato oficial): la respuesta 201/GET es {orderId,
    amountCents, currency, status}. amountCents es el importe COMERCIAL de
    la orden (débito al crédito del cliente a precios de panel) — el
    chargeCents solo existe documentado en el 402 con payUrl y viaja como
    diagnóstico, JAMÁS como el total de la orden (BUG-04)."""
    data = {"orderId": "ord_1", "status": "completed", "amountCents": 1000, "chargeCents": 950}
    r = HProxyClient._parse_order(data)
    assert r.amount_cents == 1000
    assert r.total_cents == 1000      # el total oficial es amountCents
    assert r.charge_cents == 950      # diagnóstico aparte
    assert r.status_is_final is True
    for status in ("refunded", "review", "underpaid"):
        assert HProxyClient._parse_order({"orderId": "o", "status": status, "amountCents": 1}).status == status
    assert HProxyClient._parse_order({"orderId": "o", "status": "processing", "amountCents": 1}).status_is_final is False


async def test_error_envelope_oficial_code_manda_sobre_error_humano():
    """Envolvente oficial {error: humano, code: máquina}: el código se lee de
    «code». La prosa humana de «error» jamás se convierte en código — causa
    raíz del incidente v1.6.9 (price_changed y already_applied invisibles)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={
            "error": "The order sent an `expected_amount_cents` that no longer matches the price. "
                     "Nothing was charged; the body carries the current `amountCents`.",
            "code": "price_changed",
            "requestId": "3f2b6d9c-7a1e-4c55-9d0e-2b8a5f6c1d47",
            "amountCents": 50,
            "unitPriceCents": 50,
            "quantity": 1,
        })

    client = _client(handler)
    try:
        with pytest.raises(ProviderPriceChanged) as exc_info:
            await client.create_order(product_id="residential-lite", quantity=1,
                                      idempotency_key="k-price", expected_amount_cents=100)
    finally:
        await client.aclose()
    assert exc_info.value.code == "price_changed"
    assert exc_info.value.new_amount_cents == 50
    assert exc_info.value.new_unit_price_cents == 50
    assert exc_info.value.new_quantity == 1


async def test_error_sin_code_con_prosa_no_se_convierte_en_codigo():
    """Sin «code» y con PROSA humana en «error»: HProxyError genérico con
    código vacío (la prosa nunca pasa por token máquina)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={
            "error": "The price changed since you saw it. The total is now $0.50.",
        })

    client = _client(handler)
    try:
        with pytest.raises(HProxyError) as exc_info:
            await client.create_order(product_id="residential-lite", quantity=1, idempotency_key="k3")
    finally:
        await client.aclose()
    assert exc_info.value.code == ""  # genérico: revisión humana, no éxito


async def test_error_legado_con_token_maquina_en_error_si_se_reconoce():
    """Solo cuando «error» es EXACTAMENTE un token máquina (snake_case corto)
    se acepta como código legado — p. ej. {"error": "price_changed"}."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error": "price_changed", "amountCents": 50})

    client = _client(handler)
    try:
        with pytest.raises(ProviderPriceChanged) as exc_info:
            await client.create_order(product_id="residential-lite", quantity=1, idempotency_key="k4")
    finally:
        await client.aclose()
    assert exc_info.value.code == "price_changed"
    assert exc_info.value.new_amount_cents == 50


async def test_already_applied_envelope_y_customer_credit_tipados():
    """409 already_applied → CreditAlreadyApplied (el cliente lo convierte en
    éxito en grant) y 402 customer_credit_insufficient → tipado propio."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/customer/credit"):
            return httpx.Response(409, json={
                "error": "This credit movement was already applied.",
                "code": "already_applied",
                "requestId": "mock-req",
            })
        return httpx.Response(402, json={
            "error": "Customer credit is short.",
            "code": "customer_credit_insufficient",
        })

    client = _client(handler)
    try:
        res = await client.grant_customer_credit(2500, request_id="grant-HJ-1",
                                                 reseller_customer_id="tg-111")
        assert res.get("already_applied") is True
        with pytest.raises(CustomerCreditInsufficient):
            await client.create_order(product_id="residential-lite", quantity=1,
                                      idempotency_key="k5", reseller_customer_id="tg-111")
    finally:
        await client.aclose()


async def test_get_customer_y_list_orders_forma_oficial():
    """GET /customer envuelto en «customer» con creditCents; GET /orders
    paginado con la envolvente «orders»."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/customer"):
            assert request.headers["X-Reseller-Customer-Id"] == "tg-111"
            return httpx.Response(200, json={"customer": {
                "externalId": "tg-111", "label": "Alex M.", "contactEmail": None,
                "creditCents": 2500,
                "createdAt": "2026-08-23T15:02:11+00:00",
                "lastSeenAt": "2026-08-23T16:40:03+00:00",
            }})
        assert request.url.params.get("limit") == "50"
        assert request.url.params.get("offset") == "0"
        return httpx.Response(200, json={"orders": [{
            "orderId": "ord_9", "productId": "residential-lite", "type": "PURCHASE",
            "status": "PAYMENT_RECEIVED", "quantityGb": 1.0, "amountCents": 120,
            "currency": "USD", "createdAt": "2026-07-11T09:46:05.191+00:00",
        }]})

    client = _client(handler)
    try:
        cust = await client.get_customer("tg-111")
        assert cust.credit_cents == 2500
        assert cust.external_id == "tg-111"
        rows = await client.list_orders(limit=50, reseller_customer_id="tg-111")
        assert rows[0]["orderId"] == "ord_9"
    finally:
        await client.aclose()


async def test_429_rate_limited_con_retry_after():
    """429 → RateLimitedError con Retry-After (docs: back off and retry)."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "Too many requests", "code": "rate_limited"},
                              headers={"Retry-After": "3"})

    client = _client(handler)
    try:
        with pytest.raises(RateLimitedError) as exc_info:
            await client.get_me()
    finally:
        await client.aclose()
    assert exc_info.value.retry_after == 3.0


async def test_quote_con_y_sin_cliente_importes_distintos():
    """v1.6.10: CON cabecera de cliente → amountCents = precio de PANEL; SIN
    cabecera → amountCents propio (=listCents); yourCostCents en ambas."""
    def handler(request: httpx.Request) -> httpx.Response:
        as_customer = "X-Reseller-Customer-Id" in request.headers
        return httpx.Response(200, json={
            "productId": "residential-lite", "quantity": 1, "currency": "USD",
            "unitPriceCents": 40,
            "amountCents": 50 if as_customer else 55,
            "yourCostCents": 40,
            "marginCents": 10 if as_customer else 15,
            "listCents": 55,
            "billingType": "PAYG",
        })

    client = _client(handler)
    try:
        q_coste = await client.quote_price("residential-lite", 1)
        assert q_coste.total_cents == 40           # coste
        assert q_coste.amount_cents == 55          # sin cliente: precio propio
        q_orden = await client.quote_price("residential-lite", 1, reseller_customer_id="tg-111")
        assert q_orden.order_amount_cents == 50    # importe comercial (panel)
        assert q_orden.total_cents == 40           # coste intacto
    finally:
        await client.aclose()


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
