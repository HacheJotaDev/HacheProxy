"""Cliente Mock de HProxy — SIMULACIÓN para desarrollo y pruebas.

NO realiza llamadas reales ni mueve dinero. Datos de catálogo falsos claramente
marcados como demo. Reproduce los comportamientos financieros importantes
(idempotencia por Idempotency-Key, insuficiencia de balance 402, estados de
orden, crédito idempotente por request_id) para poder probar el flujo completo.

v1.4.0 (fidelidad con la API real, BUG-01): el mock reproduce las respuestas
OFICIALES de HProxy, no la forma que el código esperaba:
- GET /products NO trae coste alguno en el nivel superior (ProductDto real);
  el coste viaja en el price door (/price, /price-list) o, si el proveedor lo
  incluye, en el objeto aditivo «price» (escalera). Los productos demo sin
  «price» quedan con coste None → «pendiente de verificar» exactamente igual
  que en producción (la causa de los $0.00 fue tratarlo como 0).
- GET /products/{id}/price responde como clave de reventa: yourCostCents
  (lo que nos debita), amountCents (lo que paga el cliente), marginCents,
  listCents, unitPriceCents, billingType, quantity, currency, productId, note.
- GET /products/{id}/price-list responde lines[] (listCents + yourCostCents +
  customerCents + marginCents + available), countries[], periods[] y partner;
  los productos por GB o por tier responden 400 no_price_list (docs oficiales).
"""

from __future__ import annotations

import uuid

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
    ProviderProduct,
    ProviderQuote,
)

# Catálogo con la forma del ProductDto REAL (spec): sin coste en el nivel
# superior. Los productos marcados «(demo)» son datos ficticios de pruebas.
MOCK_CATALOG = [
    {
        "id": "residential-lite",
        "name": "Residencial Lite (demo)",
        "family": "residential",
        "description": "Proxies residenciales rotativos por GB — PRODUCTO DEMO del modo mock",
        "shape": "gateway_gb",
        "unit": "GB",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 500,
        "pricingKind": "payg",
        "billing": {"payg": True, "subscription": False, "intervals": []},
    },
    {
        # Este lleva el objeto aditivo «price»: el parser tolerante debe
        # encontrar yourCostCents/listCents ahí (sin pasar por /price).
        "id": "residential-premium",
        "name": "Residencial Premium (demo)",
        "family": "residential",
        "description": "Residenciales premium por GB — PRODUCTO DEMO del modo mock",
        "shape": "gateway_gb",
        "unit": "GB",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 200,
        "pricingKind": "payg",
        "billing": {"payg": True, "subscription": False, "intervals": []},
        "price": {"yourCostCents": 110, "listCents": 160},
    },
    {
        "id": "ipv4-per-gb",
        "name": "IPv4 por GB (demo)",
        "family": "ipv4",
        "description": "IPv4 datacenter facturado por GB — PRODUCTO DEMO del modo mock",
        "shape": "gateway_gb",
        "unit": "GB",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 500,
        "pricingKind": "payg",
        "billing": {"payg": True, "subscription": False, "intervals": []},
    },
    {
        "id": "ipv6-per-gb",
        "name": "IPv6 por GB (demo)",
        "family": "ipv6",
        "description": "IPv6 por GB — PRODUCTO DEMO del modo mock",
        "shape": "gateway_gb",
        "unit": "GB",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 1000,
        "pricingKind": "payg",
        "billing": {"payg": True, "subscription": False, "intervals": []},
    },
    {
        "id": "isp-rotating",
        "name": "ISP Rotativo por GB (demo)",
        "family": "isp",
        "description": "ISP rotativo por GB — PRODUCTO DEMO del modo mock",
        "shape": "gateway_gb",
        "unit": "GB",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 300,
        "pricingKind": "payg",
        "billing": {"payg": True, "subscription": False, "intervals": []},
    },
    {
        # Tier mensual por Mbps (allowedQuantities = tiers fijos) con escalera.
        "id": "isp-unlimited",
        "name": "ISP Ilimitado por Mbps (demo)",
        "family": "isp",
        "description": "ISP ilimitado por tier de Mbps — PRODUCTO DEMO del modo mock",
        "shape": "gateway_time",
        "unit": "Mbps",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 10,
        "maxQuantity": 100,
        "allowedQuantities": [10, 25, 50, 100],
        "pricingKind": "tier",
        "billing": {"payg": False, "subscription": True, "intervals": ["monthly"]},
        "price": {"rungs": [
            {"quantity": 10, "yourCostCents": 800, "listCents": 1200},
            {"quantity": 25, "yourCostCents": 1800, "listCents": 2700},
            {"quantity": 50, "yourCostCents": 3200, "listCents": 4800},
            {"quantity": 100, "yourCostCents": 6000, "listCents": 9000},
        ]},
    },
    {
        # Producto APARCADO (parked): existe, no se vende (state oficial).
        "id": "ipv6-static",
        "name": "IPv6 estático (demo, aparcado)",
        "family": "ipv6",
        "description": "IPv6 estático — demo con state=parked",
        "shape": "addresses",
        "unit": "IP",
        "state": "parked",
        "available": False,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 100,
        "pricingKind": "subscription",
        "billing": {"payg": False, "subscription": True, "intervals": ["monthly"]},
    },
    {
        "id": "isp-dedicated",
        "name": "ISP dedicado por IP (demo)",
        "family": "isp",
        "description": "IP ISP dedicida por país y periodo — PRODUCTO DEMO del modo mock",
        "shape": "addresses",
        "unit": "IP",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 50,
        "pricingKind": "subscription",
        "billing": {"payg": False, "subscription": True, "intervals": ["monthly"]},
    },
    {
        # Producto móvil por IP con tabla país/periodo (price-list).
        "id": "mobile-proxies",
        "name": "Móviles por IP (demo)",
        "family": "mobile",
        "description": "Móviles por IP y periodo — PRODUCTO DEMO del modo mock",
        "shape": "addresses_mobile",
        "unit": "IP",
        "state": "active",
        "available": True,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 20,
        "pricingKind": "subscription",
        "billing": {"payg": False, "subscription": True, "intervals": ["monthly"]},
    },
    {
        # Producto FUERA del estante del bot (botShelf=False, campo oficial):
        # el sincronizador debe marcarlo no vendible en este storefront.
        "id": "scraper-api-credits",
        "name": "Scraper API credits (demo, fuera del estante)",
        "family": "ipv4",
        "description": "Créditos de la Scraper API — demo con botShelf=false",
        "shape": "gateway_gb",
        "unit": "GB",
        "state": "active",
        "available": True,
        "botShelf": False,
        "minQuantity": 1,
        "maxQuantity": 100,
        "pricingKind": "payg",
        "billing": {"payg": True, "subscription": False, "intervals": []},
    },
    {
        # Producto RETIRADO por el proveedor (state=retired): no comercial,
        # pero el historial lo conserva (nunca se rompe la clave foránea).
        "id": "ipv4-dedicated-old",
        "name": "IPv4 dedicado retirado (demo)",
        "family": "ipv4",
        "description": "IPv4 dedicado — demo con state=retired",
        "shape": "addresses",
        "unit": "IP",
        "state": "retired",
        "available": False,
        "botShelf": True,
        "minQuantity": 1,
        "maxQuantity": 100,
        "pricingKind": "subscription",
        "billing": {"payg": False, "subscription": True, "intervals": ["monthly"]},
    },
]

# Price door del mock (clave de reventa): yourCostCents = tarifa negociada
# (referencias del socio: $0.40/GB Lite, $1.10/GB Premium), listCents = precio
# público del proveedor. Productos por dirección: tabla (país, periodo).
MOCK_PRICE_DOOR = {
    "residential-lite": {"unit_cost": 40, "list": 55, "billing": "payg"},
    "residential-premium": {"unit_cost": 110, "list": 160, "billing": "payg"},
    "ipv4-per-gb": {"unit_cost": 30, "list": 45, "billing": "payg"},
    "ipv6-per-gb": {"unit_cost": 12, "list": 18, "billing": "payg"},
    "isp-rotating": {"unit_cost": 55, "list": 80, "billing": "payg"},
    "isp-unlimited": {"unit_cost": 80, "list": 120, "billing": "subscription"},  # por Mbps/mes
    "scraper-api-credits": {"unit_cost": 10, "list": 15, "billing": "payg"},
    "ipv6-static": {"unit_cost": 90, "list": 130, "billing": "subscription"},   # aparcado
    "ipv4-dedicated-old": {"unit_cost": 180, "list": 260, "billing": "subscription"},  # retirado
    # Por dirección: (país, periodo) → {your, list, customer} por IP.
    "isp-dedicated": {
        "billing": "subscription",
        "table": {
            ("USA", 30): {"your": 250, "list": 350, "customer": 420},
            ("USA", 90): {"your": 600, "list": 850, "customer": 1020},
            ("DEU", 30): {"your": 270, "list": 380, "customer": 455},
            ("DEU", 90): {"your": 640, "list": 900, "customer": 1080},
        },
    },
    "mobile-proxies": {
        "billing": "subscription",
        "table": {
            ("USA", 30): {"your": 400, "list": 550, "customer": 660},
            ("USA", 90): {"your": 1000, "list": 1400, "customer": 1680},
            ("BRA", 30): {"your": 350, "list": 500, "customer": 600},
        },
    },
}


def _mock_table_entry(product_id: str, country: str, period_days: int) -> dict | None:
    """Entrada de la tabla (país, periodo) de un producto por dirección."""
    door = MOCK_PRICE_DOOR.get(product_id)
    if not door or "table" not in door:
        return None
    table = door["table"]
    return table.get((country, period_days)) or table.get((country, 30)) or next(iter(table.values()), None)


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
        # v1.4.0: perillas para reproducir fenómenos reales de la API.
        self.hidden_products: set[str] = set()          # retirados del listado (retired)
        self.fail_quote_products: set[str] = set()     # /price falla (coste «pendiente»)
        # v1.4.1: fallos REALES del price door contra productos por dirección:
        # fail_quote_countries[pid] = países donde /price responde 400
        # unknown_country (el país no está a la venta para ese producto);
        # require_country_products = /price SIN país responde 400
        # country_required (producto mal clasificado como por-unidad).
        self.fail_quote_countries: dict[str, set[str]] = {}
        self.require_country_products: set[str] = set()

    async def aclose(self) -> None:  # pragma: no cover — paridad de interfaz
        return None

    # ---------------- catálogo ----------------

    async def list_products(self) -> list[ProviderProduct]:
        from app.integrations.hproxy.client import HProxyClient

        out = []
        for item in MOCK_CATALOG:
            if item["id"] in self.hidden_products:
                continue
            out.append(HProxyClient._parse_product(dict(item)))
        return out

    async def get_product(self, product_id: str) -> ProviderProduct | None:
        for p in await self.list_products():
            if p.product_id == product_id:
                return p
        return None

    def _unit_cost_cents(self, product_id: str, *, country: str = "USA", period_days: int = 30) -> int:
        """yourCostCents unitario con el multiplicador de pruebas aplicado."""
        door = MOCK_PRICE_DOOR.get(product_id, {})
        if "table" in door:
            entry = _mock_table_entry(product_id, country, period_days) or {"your": 100}
            base = int(entry["your"])
        else:
            base = int(door.get("unit_cost", 100))
        return max(1, round(base * self.cost_multiplier))

    async def quote_price(
        self,
        product_id: str,
        quantity: int,
        *,
        country: str | None = None,
        period_days: int | None = None,
        reseller_customer_id: str | None = None,
    ) -> ProviderQuote:
        """GET /price con la forma de clave de reventa (docs oficiales)."""
        if product_id in self.fail_quote_products:
            raise HProxyError("500 (mock): price door no disponible", status_code=500, code="internal_error")
        product = await self.get_product(product_id)
        if product is None:
            raise ProductUnavailable(f"Producto inexistente en mock: {product_id}", code="product_unavailable")
        if not country and product_id in self.require_country_products:
            raise HProxyError(
                "400 country_required: este producto se cotiza por país y periodo",
                status_code=400, code="country_required",
            )
        if country and country in self.fail_quote_countries.get(product_id, set()):
            raise HProxyError(
                f"400 unknown_country: {country} no está a la venta para este producto",
                status_code=400, code="unknown_country",
            )
        country = country or "USA"
        period_days = period_days or 30
        unit = self._unit_cost_cents(product_id, country=country, period_days=period_days)
        total = unit * int(quantity)
        door = MOCK_PRICE_DOOR.get(product_id, {})
        if "table" in door:
            entry = _mock_table_entry(product_id, country, period_days)
            list_cents = int(entry["list"] * self.cost_multiplier) if entry else None
        else:
            list_cents = int(door.get("list", 0) * self.cost_multiplier) or None
        return ProviderQuote(
            product_id=product_id,
            quantity=int(quantity),
            total_cents=total,
            unit_cents=unit,
            amount_cents=total,  # sin cliente: importe de la orden = su precio
            list_cents=list_cents,
            billing_type=door.get("billing"),
            currency="USD",
            raw={
                "productId": product_id,
                "quantity": int(quantity),
                "currency": "USD",
                "amountCents": total,
                "unitPriceCents": unit,
                "billingType": door.get("billing"),
                "yourCostCents": total,
                "listCents": list_cents,
                "marginCents": 0,
                "note": "mock: yourCostCents is debited from your balance",
            },
        )

    async def price_list(self, product_id: str, *, country: str = "USA", period_days: int | None = None) -> PriceList:
        """GET /price-list con la forma oficial (lines/countries/periods/partner)."""
        door = MOCK_PRICE_DOOR.get(product_id)
        if not door or "table" not in door:
            # Docs: «Products sold per GB or by a speed tier answer 400
            # no_price_list» — no es un error del cliente.
            raise HProxyError(
                "400 no_price_list: este producto tiene un precio por unidad, no una lista por periodo",
                status_code=400, code="no_price_list",
            )
        mult = self.cost_multiplier
        lines = []
        for (c, p), entry in sorted(door["table"].items()):
            if c != country:
                continue
            lines.append(
                PriceListLine(
                    country=c,
                    period_days=p,
                    list_cents=int(entry["list"] * mult),
                    your_cost_cents=int(entry["your"] * mult),
                    customer_cents=int(entry["customer"] * mult),
                    margin_cents=int((entry["customer"] - entry["your"]) * mult),
                    available=True,
                    raw={
                        "country": c, "periodDays": p,
                        "listCents": int(entry["list"] * mult),
                        "yourCostCents": int(entry["your"] * mult),
                        "customerCents": int(entry["customer"] * mult),
                        "marginCents": int((entry["customer"] - entry["your"]) * mult),
                        "available": True,
                    },
                )
            )
        periods = sorted({p for (c, p) in door["table"] if c == country})
        return PriceList(
            lines=lines,
            countries=sorted({c for (c, _p) in door["table"]}),
            periods=periods,
            partner={"discount": "10%", "markup": "20%", "sellable": True},
            raw={"mock": True},
        )

    async def product_options(self, product_id: str) -> dict:
        """GET /options con la forma oficial: countries (name + alpha-3) y periods."""
        door = MOCK_PRICE_DOOR.get(product_id)
        countries = ["USA", "DEU", "GBR", "FRA", "BRA", "ESP"]
        if door and "table" in door:
            countries = sorted({c for (c, _p) in door["table"]})
        names = {"USA": "Estados Unidos", "DEU": "Alemania", "GBR": "Reino Unido",
                 "FRA": "Francia", "BRA": "Brasil", "ESP": "España"}
        return {
            "mock": True,
            "countries": [{"name": names.get(c, c), "alpha3": c} for c in countries],
            "periods": [{"days": p, "label": f"{p} días"} for p in (30, 90)],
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

        charge = self._unit_cost_cents(product_id, country=country or "USA", period_days=period_days or 30) * quantity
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
