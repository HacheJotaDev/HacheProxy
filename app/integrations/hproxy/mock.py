"""Cliente Mock de HProxy — SIMULACIÓN para desarrollo y pruebas.

NO realiza llamadas reales ni mueve dinero. Datos de catálogo falsos claramente
marcados como demo. Reproduce los comportamientos financieros importantes
(idempotencia por Idempotency-Key, insuficiencia de balance 402, estados de
orden, crédito idempotente por request_id) para poder probar el flujo completo.
"""

from __future__ import annotations

import uuid

from app.integrations.hproxy.schemas import (
    HProxyError,
    InsufficientResellerBalance,
    MeInfo,
    ProductUnavailable,
    ProviderBalance,
    ProviderOrderResult,
    ProviderPlan,
    ProviderProduct,
    ProviderQuote,
)

MOCK_CATALOG = [
    {
        "id": "residential-lite",
        "name": "Residencial Lite (demo)",
        "family": "residential",
        "description": "Proxies residenciales rotativos por GB — PRODUCTO DEMO del modo mock",
        "unit": "GB",
        "state": "active",
        "yourCostCents": 20,      # $0.20/GB (tarifa de reventa indicativa)
        "minQuantity": 1,
        "maxQuantity": 500,
    },
    {
        "id": "residential-premium",
        "name": "Residencial Premium (demo)",
        "family": "residential",
        "description": "Residenciales premium por GB — PRODUCTO DEMO del modo mock",
        "unit": "GB",
        "state": "active",
        "yourCostCents": 75,
        "minQuantity": 1,
        "maxQuantity": 200,
    },
    {
        "id": "ipv4-per-gb",
        "name": "IPv4 por GB (demo)",
        "family": "ipv4",
        "description": "IPv4 datacenter facturado por GB — PRODUCTO DEMO del modo mock",
        "unit": "GB",
        "state": "active",
        "yourCostCents": 23,
        "minQuantity": 1,
        "maxQuantity": 500,
    },
    {
        "id": "ipv6-per-gb",
        "name": "IPv6 por GB (demo)",
        "family": "ipv6",
        "description": "IPv6 por GB — PRODUCTO DEMO del modo mock",
        "unit": "GB",
        "state": "active",
        "yourCostCents": 6,
        "minQuantity": 1,
        "maxQuantity": 1000,
    },
    {
        "id": "isp-rotating",
        "name": "ISP Rotativo por GB (demo)",
        "family": "isp",
        "description": "ISP rotativo por GB — PRODUCTO DEMO del modo mock",
        "unit": "GB",
        "state": "active",
        "yourCostCents": 32,
        "minQuantity": 1,
        "maxQuantity": 300,
    },
    {
        "id": "isp-dedicated",
        "name": "ISP dedicado por IP (demo)",
        "family": "isp",
        "shape": "per_ip",
        "description": "IP ISP dedicada por país y periodo — PRODUCTO DEMO del modo mock",
        "unit": "IP",
        "state": "active",
        "yourCostCents": 250,
        "minQuantity": 1,
        "maxQuantity": 50,
    },
    {
        # Producto FUERA del estante del bot (botShelf=False, campo oficial):
        # el sincronizador debe marcarlo no vendible en este storefront.
        "id": "scraper-api-credits",
        "name": "Scraper API credits (demo, fuera del estante)",
        "family": "ipv4",
        "description": "Créditos de la Scraper API — demo con botShelf=false",
        "unit": "GB",
        "state": "active",
        "yourCostCents": 10,
        "minQuantity": 1,
        "maxQuantity": 100,
        "botShelf": False,
    },
]


class MockHProxyClient:
    """Implementación de la misma interfaz que HProxyClient, sin red."""

    def __init__(self, initial_balance_cents: int = 50_000):
        self.balance_cents = initial_balance_cents
        self._orders: dict[str, dict] = {}
        self._credit_movements: dict[str, dict] = {}   # request_id -> movement
        self._customer_credit: dict[str, int] = {}
        self._plans: dict[str, dict] = {}
        self._idempotency_seen: dict[str, str] = {}    # key -> order_id
        self.fail_next_order: bool = False
        self.fail_uncertain: bool = False              # simula fallo con resultado desconocido
        self.cost_multiplier: float = 1.0              # simula subida de precios

    # ---------------- catálogo ----------------

    async def list_products(self) -> list[ProviderProduct]:
        out = []
        for item in MOCK_CATALOG:
            copy = dict(item)
            copy["yourCostCents"] = max(1, round(item["yourCostCents"] * self.cost_multiplier))
            out.append(_parse_mock_product(copy))
        return out

    async def get_product(self, product_id: str) -> ProviderProduct | None:
        for p in await self.list_products():
            if p.product_id == product_id:
                return p
        return None

    async def quote_price(
        self,
        product_id: str,
        quantity: int,
        *,
        country: str | None = None,
        period_days: int | None = None,
        reseller_customer_id: str | None = None,
    ) -> ProviderQuote:
        product = await self.get_product(product_id)
        if product is None:
            raise ProductUnavailable(f"Producto inexistente en mock: {product_id}", code="product_unavailable")
        total = product.cost_cents * quantity
        return ProviderQuote(
            product_id=product_id,
            quantity=quantity,
            total_cents=total,
            unit_cents=product.cost_cents,
            currency="USD",
            raw={"mock": True},
        )

    async def product_options(self, product_id: str) -> dict:
        return {
            "mock": True,
            "countries": ["USA", "DEU", "GBR", "FRA", "BRA", "ESP"],
            "periods": [30, 60, 90, 180, 365],
        }

    # ---------------- wallet / crédito ----------------

    async def reseller_balance(self) -> ProviderBalance:
        return ProviderBalance(balance_cents=self.balance_cents, currency="USD", raw={"mock": True})

    async def get_me(self) -> MeInfo:
        """GET /me simulado: comprobación canónica de clave (solo lectura)."""
        return MeInfo(
            user_id="mock-reseller-account",
            email=None,
            scopes=["buy", "act_as_reseller_customer"],
            daily_spend_cap_cents=None,
            raw={"mock": True},
        )

    async def grant_customer_credit(
        self,
        amount_cents: int,
        request_id: str,
        reseller_customer_id: str,
        *,
        note: str | None = None,
    ) -> dict:
        if abs(amount_cents) > 500_000:
            raise ValueError("Un movimiento de crédito no puede superar $5,000 (límite del proveedor)")
        if request_id in self._credit_movements:
            return {"mock": True, "status": "already_applied"}
        direction = "grant" if amount_cents >= 0 else "revoke"
        self._credit_movements[request_id] = {
            "amount_cents": amount_cents, "direction": direction, "customer": reseller_customer_id
        }
        current = self._customer_credit.get(reseller_customer_id, 0)
        current += amount_cents
        self._customer_credit[reseller_customer_id] = current
        return {"mock": True, "status": "ok", "balanceCents": current}

    async def set_customer_contact(self, reseller_customer_id: str, *, label: str | None = None) -> dict:
        return {"mock": True, "status": "ok"}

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
        if idempotency_key in self._idempotency_seen:
            oid = self._idempotency_seen[idempotency_key]
            return self._order_result(oid)
        if self.fail_next_order:
            self.fail_next_order = False
            raise HProxyError("Fallo simulado del proveedor", status_code=500, code="internal_error")

        product = await self.get_product(product_id)
        if product is None:
            raise ProductUnavailable("product_unavailable", code="product_unavailable")

        charge = product.cost_cents * quantity
        if self.fail_uncertain:
            # Resultado desconocido: la orden puede haberse creado pero no sabemos el estado
            oid = f"ord_{uuid.uuid4().hex[:16]}"
            self._idempotency_seen[idempotency_key] = oid
            self._orders[oid] = {
                "id": oid, "status": "processing", "product_id": product_id,
                "quantity": quantity, "customer": reseller_customer_id,
            }
            raise HProxyError("Timeout simulado con resultado desconocido", status_code=None, code="timeout")

        if self.balance_cents < charge:
            raise InsufficientResellerBalance(
                "Saldo de revendedor insuficiente en mock", status_code=402,
                code="reseller_balance_insufficient",
            )

        self.balance_cents -= charge
        oid = f"ord_{uuid.uuid4().hex[:16]}"
        self._idempotency_seen[idempotency_key] = oid
        self._orders[oid] = {
            "id": oid,
            "status": "completed",  # mock entrega inmediata
            "product_id": product_id,
            "quantity": quantity,
            "customer": reseller_customer_id,
            "country": country,
            "period_days": period_days,
            "totalCents": charge,
        }
        if product.shape == "per_gb":
            self._plans[f"pln_{oid[-12:]}"] = {
                "id": f"pln_{oid[-12:]}",
                "productId": product_id,
                "orderId": oid,
                "quantity": quantity,
                "gbUsed": 0.0,
                "gbLeft": float(quantity),
            }
        return self._order_result(oid)

    async def get_order(self, order_id: str, reseller_customer_id: str | None = None) -> ProviderOrderResult:
        if order_id not in self._orders:
            raise HProxyError(f"Orden no encontrada en mock: {order_id}", status_code=404)
        return self._order_result(order_id)

    # ---------------- entrega ----------------

    async def list_plans(self, reseller_customer_id: str) -> list[ProviderPlan]:
        out = []
        for plan in self._plans.values():
            if plan.get("customer") and plan["customer"] != reseller_customer_id:
                continue
            order = self._orders.get(plan.get("orderId") or "")
            if order and order.get("customer") and order["customer"] != reseller_customer_id:
                continue
            out.append(
                ProviderPlan(
                    plan_id=plan["id"], product_id=plan.get("productId"),
                    order_id=plan.get("orderId"), quantity=plan.get("quantity"),
                    gb_used=plan.get("gbUsed"), gb_left=plan.get("gbLeft"), raw={"mock": True},
                )
            )
        return out

    async def generate_lines(
        self, plan_id: str, *, count: int, country: str, sticky_minutes: int | None = 10,
        reseller_customer_id: str | None = None,
    ) -> dict:
        if plan_id not in self._plans:
            raise HProxyError(f"Plan no encontrado en mock: {plan_id}", status_code=404)
        lines = [f"demo-{country.lower()}-{i}.demo.hjproxy.local:8080:user{i}:pass{i}" for i in range(1, count + 1)]
        return {"mock": True, "lines": lines, "planId": plan_id, "country": country}

    async def list_proxies(self, order_id: str, reseller_customer_id: str) -> list[dict]:
        order = self._orders.get(order_id)
        if not order or (order.get("customer") and order["customer"] != reseller_customer_id):
            return []
        return [
            {
                "id": f"px_{order_id[-8:]}_{i}",
                "host": f"ded{i}.{order_id[-8:]}.demo.hjproxy.local",
                "port": 1080,
                "user": f"u{i}",
                "pass": f"p{i}",
                "country": order.get("country") or "USA",
                "periodDays": order.get("period_days") or 30,
            }
            for i in range(1, (order.get("quantity") or 0) + 1)
        ]

    # ---------------- utilidades de prueba ----------------

    def _order_result(self, order_id: str) -> ProviderOrderResult:
        o = self._orders[order_id]
        return ProviderOrderResult(
            order_id=order_id,
            status=o["status"],
            status_is_final=o["status"] in {"completed", "failed", "refunded", "cancelled"},
            total_cents=o.get("totalCents"),
            raw={"mock": True},
        )


def _parse_mock_product(item: dict) -> ProviderProduct:
    shape = "per_ip" if item.get("shape") in ("per_ip", "addresses") else "per_gb"
    allowed_q = [int(q) for q in (item.get("allowedQuantities") or []) if str(q).isdigit()]
    return ProviderProduct(
        product_id=item["id"],
        name=item["name"],
        family=item.get("family"),
        description=item.get("description"),
        shape=shape,
        unit=item.get("unit", "GB"),
        state=item.get("state"),
        available=item.get("state") == "active",
        # Campo oficial botShelf: los productos demo están en el estante salvo
        # los marcados expresamente fuera (para probar el filtro).
        bot_shelf=bool(item.get("botShelf", True)),
        allowed_quantities=allowed_q,
        min_quantity=item.get("minQuantity", 1),
        max_quantity=item.get("maxQuantity"),
        cost_cents=item["yourCostCents"],
        currency="USD",
        cost_is_final_resale=False,
        raw={"mock": True},
    )
