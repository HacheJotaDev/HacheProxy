"""Cliente HTTP real de HProxy (httpx), sobre la API oficial /api/v1.

Endpoints usados (verificados en https://hproxy.com/docs):
- GET  /products                              — catálogo
- GET  /products/{id}/price?quantity=N[&country=][&period_days=] — cotización
- GET  /products/{id}/options                 — países/periodos (per-IP)
- POST /orders  {product_id, quantity[, fulfillment_meta][, expected_amount_cents]}
      + Idempotency-Key (OBLIGATORIO en clave de reventa)
      + X-Reseller-Customer-Id (cliente final aislado)
- GET  /orders/{id}                           — estado (completed/...)
- GET  /plans                                 — planes del cliente
- POST /plans/{id}/generate {count, country, stickyMinutes} — líneas de proxy
- GET  /proxies?order_id=...                  — IPs dedicadas con credenciales
- GET  /wallet                                — balance de revendedor {balanceCents}
- PUT  /customer/credit {amount_cents, direction, request_id, note} — crédito del cliente final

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
    ProductUnavailable,
    ProviderBalance,
    ProviderOrderResult,
    ProviderPlan,
    ProviderProduct,
    ProviderQuote,
)

logger = logging.getLogger(__name__)

ERROR_MAP = {
    "reseller_balance_insufficient": InsufficientResellerBalance,
    "customer_credit_insufficient": HProxyError,
    "product_unavailable": ProductUnavailable,
    "ip_not_allowed": HProxyError,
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
        total = self._first_cents(
            data, ("yourCostCents", "totalCents", "total_cents", "amountCents", "amount_cents")
        )
        if total is None:
            raise HProxyError(f"Cotización sin importe reconocido para {product_id}: {data}")
        unit = self._first_cents(data, ("unitCostCents", "unitCents", "unit_cents"))
        return ProviderQuote(
            product_id=product_id,
            quantity=quantity,
            total_cents=int(total),
            unit_cents=int(unit) if unit is not None else None,
            currency="USD",
            raw=data if isinstance(data, dict) else {},
        )

    async def product_options(self, product_id: str) -> dict:
        """Países y periodos disponibles (per-IP). Respuesta cruda y tolerante."""
        data = await self._request("GET", f"/products/{product_id}/options")
        return data if isinstance(data, dict) else {"raw": data}

    # ---------------- wallet / crédito ----------------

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
        """PUT /customer/credit — idempotente por request_id (409 already_applied si repite)."""
        body: dict = {
            "amount_cents": int(amount_cents),
            "direction": "grant" if amount_cents >= 0 else "revoke",
            "request_id": request_id,
        }
        if abs(amount_cents) > 500_000:
            raise ValueError("Un movimiento de crédito no puede superar $5,000 (límite del proveedor)")
        if note:
            body["note"] = note[:200]
        return await self._request(
            "PUT",
            "/customer/credit",
            json_body=body,
            headers=self._as_customer(reseller_customer_id),
        )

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
                    product_id=str(item.get("productId") or item.get("product_id") or item.get("product") or "") or None,
                    order_id=str(item.get("orderId") or item.get("order_id") or item.get("order") or "") or None,
                    quantity=item.get("quantity"),
                    gb_used=self._float_or_none(item.get("gbUsed") or item.get("gb_used")),
                    gb_left=self._float_or_none(item.get("gbLeft") or item.get("gb_left")),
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
        if not isinstance(item, dict):
            item = {}
        pid = str(item.get("id") or item.get("productId") or item.get("product_id") or "")
        family = item.get("family")
        shape = cls._shape_for(item)
        unit = str(item.get("unit") or ("GB" if shape == "per_gb" else "IP"))
        bounds = item.get("quantityBounds") or item.get("bounds") or {}
        min_q = int(bounds.get("minQuantity") or bounds.get("min") or item.get("minQuantity") or 1)
        max_q = bounds.get("maxQuantity") or bounds.get("max") or item.get("maxQuantity")
        cost = cls._first_cents(item, ("yourCostCents", "costCents", "priceCents", "price_cents", "cost_cents"))
        return ProviderProduct(
            product_id=pid,
            name=str(item.get("name") or item.get("title") or pid or "Producto"),
            family=str(family) if family else None,
            description=str(item.get("description") or "") or None,
            shape=shape,
            unit=unit,
            state=str(item.get("state") or item.get("lifecycle") or "") or None,
            available=bool(item.get("available", (item.get("state") or "active") == "active")),
            min_quantity=max(1, min_q),
            max_quantity=int(max_q) if max_q else None,
            cost_cents=int(cost or 0),
            currency="USD",
            cost_is_final_resale=False,
            raw=item,
        )

    @classmethod
    def _parse_order(cls, data: Any) -> ProviderOrderResult:
        item = data if isinstance(data, dict) else {}
        oid = str(item.get("id") or item.get("orderId") or item.get("order_id") or "")
        status = str(item.get("status") or item.get("state") or "unknown").lower()
        final = status in {"completed", "failed", "refunded", "cancelled"}
        total = cls._first_cents(item, ("totalCents", "total_cents", "chargedCents", "amountCents"))
        return ProviderOrderResult(
            order_id=oid, status=status, status_is_final=final, total_cents=total, raw=item
        )

    @staticmethod
    def _shape_for(item: dict) -> str:
        shape = str(item.get("shape") or "").lower()
        if shape in {"per_ip", "ip", "dedicated"}:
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
