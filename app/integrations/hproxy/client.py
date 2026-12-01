"""Cliente HTTP real de HProxy (httpx), sobre la API oficial /api/v1.

Endpoints verificados contra la spec oficial OpenAPI del proveedor
(https://hproxy.com/api/v1/openapi.json — «HProxy Reseller API», descargada y
auditada en v1.2.0; sondas de solo lectura sin clave para confirmar rutas):
- GET  /products                              — catálogo (id, name, min/maxQuantity, state, available, botShelf…)
- GET  /products/{id}/price?quantity=N[&country=][&period_days=] — cotización
      Autoritativa. SIN X-Reseller-Customer-Id: tarifa acordada del socio (NUESTRO
      COSTO). CON la cabecera: lista de precios minorista del socio (lo que paga
      el cliente final). Los montos cobrados a NUESTRO monedero van en la orden
      (amountCents/chargeCents).
- GET  /products/{id}/options                 — países/periodos (per-IP)
- POST /orders  {product_id, quantity[, fulfillment_meta][, expected_amount_cents]}
      + Idempotency-Key (recomendado por la spec: «use your internal order id»)
      + X-Reseller-Customer-Id (cliente final aislado; scope act_as_reseller_customer)
      Respuesta: {orderId, status, amountCents, chargeCents, payUrl?}
      409 price_changed si expected_amount_cents ya no coincide (nada se cobra);
      409 product_unavailable si aparcado; 402 códigos estables de saldo.
- GET  /orders/{id}                           — estado público
      (awaiting_payment|processing|completed|failed|review|refunded|cancelled|underpaid)
- GET  /plans                                 — planes del cliente (dataGbTotal/dataGbRemaining)
- POST /plans/{id}/generate {count, country, stickyMinutes} — líneas ({lines: [string]})
- GET  /proxies?order_id=…                    — IPs dedicadas (ip, portHttp/portSocks, username, password)
- GET  /wallet                               — balance del monedero del socio {balanceCents}
- GET  /me                                    — comprobación canónica de clave + scopes
- PUT  /customer/credit {amount_cents, direction, request_id, note} — crédito del
      cliente final, idempotente por request_id (409 already_applied = ya aplicado)

TODO el dinero viaja en céntimos enteros. Este cliente NO recubre errores como
éxito: cualquier respuesta inesperada lanza HProxyError.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.integrations.hproxy.schemas import (
    HProxyError,
    InsufficientResellerBalance,
    MeInfo,
    PriceList,
    PriceListLine,
    ProductUnavailable,
    ProviderBalance,
    ProviderOrderResult,
    ProviderPlan,
    ProviderPriceChanged,
    ProviderProduct,
    ProviderQuote,
)

logger = logging.getLogger(__name__)

# Códigos de error ESTABLES de la spec oficial (https://hproxy.com/api/v1/openapi.json).
# 402: familia de saldo (varios códigos, mismo tratamiento operativo: revisar/recargar).
# 409: price_changed (nada cobrado, hay que re-cotizar) y product_unavailable.
# already_applied NO está aquí: es ÉXITO idempotente de PUT /customer/credit.
ERROR_MAP = {
    "reseller_balance_insufficient": InsufficientResellerBalance,
    "insufficient_balance": InsufficientResellerBalance,
    "key_spend_cap_reached": InsufficientResellerBalance,
    "customer_credit_insufficient": HProxyError,
    "product_unavailable": ProductUnavailable,
    "price_changed": ProviderPriceChanged,
    "unknown_field": HProxyError,
}


class HProxyClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://hproxy.com/api/v1",
        timeout: float = 30.0,
    ):
        if not api_key:
            raise ValueError("HProxyClient requiere HPROXY_API_KEY")
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"X-API-Key": api_key, "Content-Type": "application/json"},
            timeout=timeout,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    # ---------------- interno ----------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        params: dict | None = None,
        headers: dict | None = None,
    ) -> Any:
        try:
            resp = await self._client.request(
                method, path, json=json_body, params=params, headers=headers or {}
            )
        except httpx.HTTPError as exc:
            raise HProxyError(f"Error de conexión con HProxy: {exc}") from exc
        if resp.status_code >= 400:
            try:
                body = resp.json()
            except Exception:
                body = {"raw": resp.text[:200]}
            code = str(body.get("error") or body.get("code") or body.get("detail") or "")
            exc_cls = ERROR_MAP.get(code, HProxyError)
            raise exc_cls(
                f"HProxy {resp.status_code} en {method} {path}: {code or body}",
                status_code=resp.status_code,
                code=code,
            )
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json()

    @staticmethod
    def _as_customer(reseller_customer_id: str | None) -> dict:
        return {"X-Reseller-Customer-Id": reseller_customer_id} if reseller_customer_id else {}

    # ---------------- catálogo ----------------

    async def list_products(self) -> list[ProviderProduct]:
        data = await self._request("GET", "/products")
        items = data if isinstance(data, list) else data.get("products") or data.get("data") or []
        out: list[ProviderProduct] = []
        for item in items or []:
            out.append(self._parse_product(item))
        return out

    async def get_product(self, product_id: str) -> ProviderProduct | None:
        try:
            data = await self._request("GET", f"/products/{product_id}")
        except HProxyError as exc:
            if exc.status_code == 404:
                return None
            raise
        return self._parse_product(data if isinstance(data, dict) else {})

    async def quote_price(
        self,
        product_id: str,
        quantity: int,
        *,
        country: str | None = None,
        period_days: int | None = None,
        reseller_customer_id: str | None = None,
    ) -> ProviderQuote:
        """GET /products/{id}/price — cotización autoritativa.

        Docs oficiales (products): en clave de reventa la respuesta dice
        `yourCostCents` (lo que nos debit), `amountCents` (lo que paga el
        cliente), `marginCents`, `listCents` (su precio) y `note`; la spec
        OpenAPI fija además `unitPriceCents` y `billingType`. SIN
        X-Reseller-Customer-Id cotizamos NUESTRO coste: `yourCostCents`
        es la fuente; `amountCents`/`listCents` son el respaldo (su precio,
        nunca 0 ni nulo reinterpretado).
        """
        params: dict = {"quantity": quantity}
        if country:
            params["country"] = country
        if period_days:
            params["period_days"] = period_days
        data = await self._request(
            "GET",
            f"/products/{product_id}/price",
            params=params,
            headers=self._as_customer(reseller_customer_id),
        )
        if not isinstance(data, dict):
            raise HProxyError(f"Cotización sin objeto JSON para {product_id}: {type(data).__name__}")
        cost = self._first_cents(data, ("yourCostCents",))
        fallback = self._first_cents(data, ("listCents", "amountCents"))
        if cost is None and fallback is None:
            raise HProxyError(
                f"Cotización sin importe reconocido para {product_id} "
                f"(ni yourCostCents ni listCents/amountCents): {data}"
            )
        return ProviderQuote(
            product_id=product_id,
            quantity=quantity,
            total_cents=int(cost if cost is not None else fallback),
            unit_cents=self._first_cents(data, ("unitPriceCents", "unitCents")),
            amount_cents=self._first_cents(data, ("amountCents",)),
            list_cents=self._first_cents(data, ("listCents",)),
            billing_type=data.get("billing_type") if isinstance(data.get("billing_type"), str) else None,
            currency="USD",
            raw=data,
        )

    async def price_list(self, product_id: str, *, country: str = "USA", period_days: int | None = None) -> PriceList:
        """GET /products/{id}/price-list?country=XXX — tabla de periodos.

        Docs oficiales: cada línea lleva `listCents` (su precio para la
        orden) y `available`; en clave de reventa añade `yourCostCents`,
        `customerCents` y `marginCents`, y `partner` declara descuento,
        markup y si el producto está en tu catálogo. Los productos por GB o
        por tier responden 400 `no_price_list` (no es error del cliente).
        """
        params: dict = {"country": country}
        if period_days:
            params["period_days"] = period_days
        data = await self._request("GET", f"/products/{product_id}/price-list", params=params)
        if not isinstance(data, dict):
            data = {"raw": data}
        lines: list[PriceListLine] = []
        for line in data.get("lines") or []:
            if not isinstance(line, dict):
                continue
            lines.append(
                PriceListLine(
                    country=line.get("country") or country,
                    period_days=line.get("periodDays") or line.get("period_days"),
                    carrier=line.get("carrier"),
                    service=line.get("service"),
                    rotation=line.get("rotation"),
                    list_cents=self._cents_or_none(line.get("listCents")),
                    your_cost_cents=self._cents_or_none(line.get("yourCostCents")),
                    customer_cents=self._cents_or_none(line.get("customerCents")),
                    margin_cents=self._cents_or_none(line.get("marginCents")),
                    available=bool(line.get("available", True)),
                    raw=line,
                )
            )
        return PriceList(
            lines=lines,
            countries=[str(c) for c in (data.get("countries") or []) if c],
            periods=[int(p) for p in (data.get("periods") or []) if str(p).isdigit()],
            partner=data.get("partner") if isinstance(data.get("partner"), dict) else {},
            raw=data,
        )

    async def product_options(self, product_id: str) -> dict:
        """Países y periodos disponibles (per-IP). Respuesta cruda y tolerante."""
        data = await self._request("GET", f"/products/{product_id}/options")
        return data if isinstance(data, dict) else {"raw": data}

    # ---------------- wallet / crédito ----------------

    async def get_me(self) -> MeInfo:
        """GET /me — comprobación canónica de clave (spec oficial).

        «Is my key live?»: acepta cualquier clave válida y devuelve la cuenta
        actuante + los scopes. SOLO LECTURA. El flujo de reventa necesita los
        scopes `buy` y `act_as_reseller_customer`.
        """
        data = await self._request("GET", "/me")
        uid = str(data.get("userId") or data.get("user_id") or "")
        if not uid:
            raise HProxyError(f"GET /me sin userId reconocible: {data}")
        return MeInfo(
            user_id=uid,
            email=data.get("email"),
            scopes=[str(s) for s in (data.get("scopes") or [])],
            daily_spend_cap_cents=data.get("dailySpendCapCents"),
            raw=data if isinstance(data, dict) else {},
        )

    async def reseller_balance(self) -> ProviderBalance:
        data = await self._request("GET", "/wallet")
        cents = self._first_cents(data, ("balanceCents", "balance_cents", "balance"))
        if cents is None:
            raise HProxyError(f"GET /wallet sin balanceCents reconocible: {data}")
        return ProviderBalance(balance_cents=int(cents), currency="USD", raw=data if isinstance(data, dict) else {})

    async def grant_customer_credit(
        self,
        amount_cents: int,
        request_id: str,
        reseller_customer_id: str,
        *,
        note: str | None = None,
    ) -> dict:
        """PUT /customer/credit — idempotente por request_id (spec oficial).

        Un reintento con el mismo request_id responde `409 already_applied`:
        el movimiento YA se aplicó, no es un error — se devuelve como éxito
        para que una reintentada idempotente nunca pare el aprovisionamiento.
        """
        body: dict = {
            "amount_cents": int(amount_cents),
            "direction": "grant" if amount_cents >= 0 else "revoke",
            "request_id": request_id,
        }
        if abs(amount_cents) > 500_000:
            # Tope conservador propio (el proveedor aplica su propio techo por
            # movimiento, no publicado en la spec; nuestros pedidos son menores).
            raise ValueError("Un movimiento de crédito no puede superar $5,000 (límite interno)")
        if note:
            body["note"] = note[:200]
        try:
            return await self._request(
                "PUT",
                "/customer/credit",
                json_body=body,
                headers=self._as_customer(reseller_customer_id),
            )
        except HProxyError as exc:
            if exc.status_code == 409 and exc.code == "already_applied":
                return {"already_applied": True}
            raise

    async def set_customer_contact(self, reseller_customer_id: str, *, label: str | None = None) -> dict:
        body: dict = {}
        if label:
            body["label"] = label[:120]
        return await self._request(
            "PUT", "/customer/contact", json_body=body, headers=self._as_customer(reseller_customer_id)
        )

    # ---------------- órdenes ----------------

    async def create_order(
        self,
        *,
        product_id: str,
        quantity: int,
        idempotency_key: str,
        reseller_customer_id: str | None = None,
        country: str | None = None,
        period_days: int | None = None,
        expected_amount_cents: int | None = None,
    ) -> ProviderOrderResult:
        body: dict = {"product_id": product_id, "quantity": int(quantity)}
        if country or period_days:
            meta: dict = {}
            if country:
                meta["country"] = country
            if period_days:
                meta["period_days"] = period_days
            body["fulfillment_meta"] = meta
        if expected_amount_cents is not None:
            body["expected_amount_cents"] = int(expected_amount_cents)
        headers = {"Idempotency-Key": idempotency_key}
        headers.update(self._as_customer(reseller_customer_id))
        data = await self._request("POST", "/orders", json_body=body, headers=headers)
        return self._parse_order(data)

    async def get_order(self, order_id: str, reseller_customer_id: str | None = None) -> ProviderOrderResult:
        data = await self._request(
            "GET", f"/orders/{order_id}", headers=self._as_customer(reseller_customer_id)
        )
        return self._parse_order(data)

    # ---------------- entrega ----------------

    async def list_plans(self, reseller_customer_id: str) -> list[ProviderPlan]:
        data = await self._request("GET", "/plans", headers=self._as_customer(reseller_customer_id))
        items = data if isinstance(data, list) else data.get("plans") or data.get("data") or []
        out: list[ProviderPlan] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or item.get("planId") or item.get("plan_id") or "")
            if not pid:
                continue
            out.append(
                ProviderPlan(
                    plan_id=pid,
                    product_id=str(item.get("productId") or item.get("product") or item.get("product_id") or "") or None,
                    order_id=str(item.get("orderId") or item.get("order_id") or item.get("order") or "") or None,
                    quantity=item.get("quantity"),
                    # Campos oficiales: dataGbTotal / dataGbRemaining
                    gb_used=self._float_or_none(
                        item.get("dataGbTotal") and (item.get("dataGbTotal") - (item.get("dataGbRemaining") or 0))
                        or item.get("gbUsed") or item.get("gb_used")
                    ),
                    gb_left=self._float_or_none(item.get("dataGbRemaining") or item.get("gbLeft") or item.get("gb_left")),
                    raw=item,
                )
            )
        return out

    async def generate_lines(
        self,
        plan_id: str,
        *,
        count: int,
        country: str,
        sticky_minutes: int | None = 10,
        reseller_customer_id: str | None = None,
    ) -> dict:
        """POST /plans/{id}/generate — devuelve la respuesta cruda (líneas de proxy).

        El formato exacto de la respuesta no está documentado públicamente con
        campos fijos: se devuelve tal cual (dict) y el bot lo interpreta de forma
        tolerante (listas de strings u objetos con host/port/user/pass).
        """
        body: dict = {"count": int(count), "country": country}
        if sticky_minutes:
            body["stickyMinutes"] = int(sticky_minutes)
        return await self._request(
            "POST",
            f"/plans/{plan_id}/generate",
            json_body=body,
            headers=self._as_customer(reseller_customer_id),
        )

    async def list_proxies(self, order_id: str, reseller_customer_id: str) -> list[dict]:
        data = await self._request(
            "GET", "/proxies", params={"order_id": order_id}, headers=self._as_customer(reseller_customer_id)
        )
        items = data if isinstance(data, list) else data.get("proxies") or data.get("data") or []
        return [i for i in items if isinstance(i, dict)]

    # ---------------- parsing tolerante ----------------

    @classmethod
    def _parse_product(cls, item: dict) -> ProviderProduct:
        """ProductDto real → ProviderProduct. Coste tri-state (BUG-01).

        La spec (ProductDto) NO define coste alguno en el nivel superior: los
        importes van en el objeto aditivo `price` («a ladder's rungs in cents,
        or where the live quote lives … the charged number always comes from
        the price door») o en el price door (/price, /price-list). Aquí se
        intenta el objeto `price` de forma tolerante (yourCostCents/listCents
        directos o peldaños de escalera), y si no hay nada VERIFICABLE el
        coste queda None («pendiente de verificar») — jamás 0.
        """
        if not isinstance(item, dict):
            item = {}
        pid = str(item.get("id") or item.get("productId") or item.get("product_id") or "")
        family = item.get("family")
        shape = cls._shape_for(item)
        unit = str(item.get("unit") or ("GB" if shape == "per_gb" else "IP"))
        # Campos oficiales (spec): minQuantity/maxQuantity arriba, y
        # allowedQuantities = tamaños de pack fijos si el producto solo se
        # vende en cantidades concretas (si no, null).
        allowed_q = [int(q) for q in (item.get("allowedQuantities") or []) if str(q).isdigit()]
        bounds = item.get("quantityBounds") or item.get("bounds") or {}
        min_q = int(bounds.get("minQuantity") or bounds.get("min") or item.get("minQuantity") or 1)
        max_q = bounds.get("maxQuantity") or bounds.get("max") or item.get("maxQuantity")
        if allowed_q:
            min_q = min(min_q, min(allowed_q))
            max_q = max_q or max(allowed_q)
        cost, list_cents = cls._cost_from_item(item)
        return ProviderProduct(
            product_id=pid,
            name=str(item.get("name") or item.get("title") or pid or "Producto"),
            family=str(family) if family else None,
            description=str(item.get("description") or "") or None,
            shape=shape,
            unit=unit,
            state=str(item.get("state") or item.get("lifecycle") or "") or None,
            available=bool(item.get("available", (item.get("state") or "active") == "active")),
            bot_shelf=bool(item.get("botShelf", True)),
            allowed_quantities=allowed_q,
            min_quantity=max(1, min_q),
            max_quantity=int(max_q) if max_q else None,
            cost_cents=cost,
            list_cents=list_cents,
            currency="USD",
            cost_is_final_resale=False,
            raw=item,
        )

    @classmethod
    def _cost_from_item(cls, item: dict) -> tuple[int | None, int | None]:
        """(yourCostCents, listCents) tolerantes del objeto `price`.

        El formato exacto de `price` no está publicado en la spec (aditivo
        2026-09-06): se aceptan yourCostCents/listCents directos y peldaños
        de escalera (lista bajo rungs/tiers/ladder; objetos con
        yourCostCents o unitCostCents). Fuente alternativa tolerada: campos
        planos heredados (compatibilidad con respuestas ya sincronizadas).
        Cualquier valor nulo, ausente o no numérico → None (pendiente): un
        coste desconocido NO se interpreta como $0.00.
        """
        price = item.get("price")
        candidates: list[object] = []
        if isinstance(price, dict):
            candidates.append(price)
            for key in ("rungs", "tiers", "ladder"):
                for rung in price.get(key) or []:
                    if isinstance(rung, dict):
                        candidates.append(rung)
        elif isinstance(price, list):
            candidates.extend(r for r in price if isinstance(r, dict))
        # Compatibilidad: campos planos heredados (si algún entorno los trae).
        candidates.append(item)

        def first_cents(keys: tuple[str, ...]) -> int | None:
            for cand in candidates:
                if isinstance(cand, dict):
                    got = cls._cents_or_none(cand.get(keys[0]))
                    if got is None and len(keys) > 1:
                        got = cls._cents_or_none(cand.get(keys[1]))
                    if got is not None:
                        return got
            return None

        return (
            first_cents(("yourCostCents", "costCents")),
            first_cents(("listCents", "priceCents")),
        )

    @staticmethod
    def _cents_or_none(v: object) -> int | None:
        """Céntimos como int o None si es nulo/ausente/no numérico."""
        if isinstance(v, bool) or v is None:
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _parse_order(cls, data: Any) -> ProviderOrderResult:
        item = data if isinstance(data, dict) else {}
        oid = str(item.get("orderId") or item.get("id") or item.get("order_id") or "")
        status = str(item.get("status") or item.get("state") or "unknown").lower()
        # Vocabulario público oficial: awaiting_payment|processing|completed|
        # failed|review|refunded|cancelled|underpaid
        final = status in {"completed", "failed", "refunded", "cancelled"}
        # Respuesta oficial: {orderId, status, amountCents, chargeCents, …}.
        # chargeCents = el cargo real a NUESTRO monedero (costo); amountCents,
        # el importe de la orden.
        total = cls._first_cents(item, ("chargeCents", "amountCents", "totalCents", "total_cents"))
        return ProviderOrderResult(
            order_id=oid, status=status, status_is_final=final, total_cents=total, raw=item
        )

    @staticmethod
    def _shape_for(item: dict) -> str:
        # Formas oficiales (spec): gateway_gb | gateway_time | addresses | addresses_mobile
        shape = str(item.get("shape") or "").lower()
        if shape in {"gateway_gb", "gateway_time"}:
            return "per_gb"
        if shape in {"addresses", "addresses_mobile", "per_ip", "ip", "dedicated"}:
            return "per_ip"
        if shape in {"tier", "speed"}:
            return "tier"
        unit = str(item.get("unit") or "").upper()
        if unit in {"IP", "IPS"}:
            return "per_ip"
        if "Mbps" in unit:
            return "tier"
        return "per_gb"

    @staticmethod
    def _first_cents(data: Any, keys: tuple[str, ...]) -> int | None:
        if not isinstance(data, dict):
            return None
        for k in keys:
            if k in data and data[k] is not None:
                try:
                    return int(data[k])
                except (TypeError, ValueError):
                    continue
        return None

    @staticmethod
    def _float_or_none(v: Any) -> float | None:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None
