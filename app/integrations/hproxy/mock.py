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
    CreditAlreadyApplied,
    CustomerCreditInsufficient,
    HProxyError,
    InsufficientResellerBalance,
    MeInfo,
    PriceList,
    PriceListLine,
    ProductUnavailable,
    ProviderBalance,
    ProviderCustomerInfo,
    ProviderOrderResult,
    ProviderPlan,
    ProviderPriceChanged,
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
# (referencias del socio: $0.40/GB Lite, $1.10/GB Premium), customer = precio
# de PANEL del socio (lo que paga el cliente final a nuestros precios — el
# amountCents con X-Reseller-Customer-Id), listCents = precio público del
# proveedor. Productos por dirección: tabla (país, periodo).
# v1.6.10: los tres importes son DISTINTOS por diseño — el incidente real
# (venta Telegram 100c vs amountCents 50c) se reproduce con
# residential-lite: cost 40, panel 50, list 55.
MOCK_PRICE_DOOR = {
    "residential-lite": {"unit_cost": 40, "customer": 50, "list": 55, "billing": "payg"},
    "residential-premium": {"unit_cost": 110, "customer": 145, "list": 160, "billing": "payg"},
    "ipv4-per-gb": {"unit_cost": 30, "customer": 40, "list": 45, "billing": "payg"},
    "ipv6-per-gb": {"unit_cost": 12, "customer": 16, "list": 18, "billing": "payg"},
    "isp-rotating": {"unit_cost": 55, "customer": 70, "list": 80, "billing": "payg"},
    "isp-unlimited": {"unit_cost": 80, "customer": 105, "list": 120, "billing": "subscription"},  # por Mbps/mes
    "scraper-api-credits": {"unit_cost": 10, "customer": 14, "list": 15, "billing": "payg"},
    "ipv6-static": {"unit_cost": 90, "customer": 115, "list": 130, "billing": "subscription"},   # aparcado
    "ipv4-dedicated-old": {"unit_cost": 180, "customer": 230, "list": 260, "billing": "subscription"},  # retirado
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


class MockHProxyClient:
    """Implementación de la misma interfaz que HProxyClient, sin red.

    v1.6.10 (fidelidad con la API oficial verificada en la spec + llms-full):
    - Envolvente de errores OFICIAL: {"error": <prosa humana>, "code":
      <código máquina>, "requestId": ...}. El 409 de crédito repetido
      responde code=already_applied con la prosa real («This credit movement
      was already applied.») — exactamente el incidente v1.6.9.
    - Modelo monetario oficial: la orden corre COMO el cliente y debita SU
      crédito (amountCents a precios de panel) Y nuestro balance
      (yourCostCents) en la misma transacción; si el crédito es corto →
      402 customer_credit_insufficient; si el balance es corto →
      402 reseller_balance_insufficient; nada a medias.
    - POST /orders exige Idempotency-Key; reintento con la misma clave
      CONVERGE a la misma orden.
    """

    def __init__(self, initial_balance_cents: int = 50_000):
        import copy

        self.balance_cents = initial_balance_cents
        # v1.6.10: door POR INSTANCIA (copia profunda) — las perillas que
        # mutan precios (price_changed_on) no deben filtrarse entre pruebas
        # ni entre instancias del contenedor.
        self.price_door: dict = copy.deepcopy(MOCK_PRICE_DOOR)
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
        # v1.6.10: perillas del incidente real.
        # price_changed_on[pid] = nuevo precio de PANEL unitario que el
        # proveedor devuelve en el primer 409 price_changed (y que pasa a ser
        # el vigente). Tras el 409, el reintento con expected corregido crea
        # la orden (misma Idempotency-Key).
        self.price_changed_on: dict[str, int] = {}
        self._price_changed_seen: set[str] = set()      # idempotency_keys que ya recibieron el 409
        # duplicate_keys = claves que responden 409 duplicate (cuerpo distinto
        # con la misma Idempotency-Key).
        self.duplicate_keys: set[str] = set()
        # fail_next_credit_request: request_id que responde 500 (fallo de red
        # en el PUT de crédito DESPUÉS de aplicarse — movimiento perdido).
        self.fail_next_credit_request: set[str] = set()
        # fail_order_attempts: número de intentos de POST /orders que fallan
        # con 500 ANTES de funcionar (fallos persistentes → revisión tras el
        # reintento inmediato único con la misma clave).
        self.fail_order_attempts: int = 0
        # fail_malformed_attempts: intentos de POST /orders que responden
        # 502 con cuerpo SIN envolvente (HTML crudo) — error sin estructura.
        self.fail_malformed_attempts: int = 0
        # credit_read_override: lectura FORZADA de GET /customer por cliente
        # (carrera real: el saldo cambia entre la lectura y la orden).
        self.credit_read_override: dict[str, int] = {}

    @staticmethod
    def _err(status: int, code: str, human: str, exc_cls: type = HProxyError) -> HProxyError:
        """Error TIPADO con la ENVOLVENTE OFICIAL {error, code, requestId}.

        Las pruebas (y el ERROR_MAP del cliente real) tratan las clases:
        el código máquina viaja en body["code"] y la excepción es del tipo
        que la API real produciría tras el mapeo.
        """
        return exc_cls(
            f"HProxy {status} (mock) [{code}]: {human}",
            status_code=status,
            code=code,
            body={"error": human, "code": code, "requestId": f"mock-{code}"},
        )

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

    def _mock_table_entry(self, product_id: str, country: str, period_days: int) -> dict | None:
        """Entrada de la tabla (país, periodo) de un producto por dirección."""
        door = self.price_door.get(product_id)
        if not door or "table" not in door:
            return None
        table = door["table"]
        return table.get((country, period_days)) or table.get((country, 30)) or next(iter(table.values()), None)

    def _unit_cost_cents(self, product_id: str, *, country: str = "USA", period_days: int = 30) -> int:
        """yourCostCents unitario con el multiplicador de pruebas aplicado."""
        door = self.price_door.get(product_id, {})
        if "table" in door:
            entry = self._mock_table_entry(product_id, country, period_days) or {"your": 100}
            base = int(entry["your"])
        else:
            base = int(door.get("unit_cost", 100))
        return max(1, round(base * self.cost_multiplier))

    def _customer_unit_cents(self, product_id: str, *, country: str = "USA", period_days: int = 30) -> int:
        """Precio de PANEL unitario (amountCents con cabecera de cliente).

        v1.6.10: campo `customer` del price door; con cost_multiplier NO se
        multiplica (es NUESTRO precio de panel, no el coste del proveedor —
        el multiplicador simula subidas de precio del PROVEEDOR).
        """
        door = self.price_door.get(product_id, {})
        if "table" in door:
            entry = self._mock_table_entry(product_id, country, period_days) or {"customer": 130}
            return int(entry["customer"])
        return int(door.get("customer") or door.get("list") or 100)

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
        total_cost = unit * int(quantity)
        door = self.price_door.get(product_id, {})
        if "table" in door:
            entry = self._mock_table_entry(product_id, country, period_days)
            list_unit = int(entry["list"] * self.cost_multiplier) if entry else None
        else:
            list_unit = int(door.get("list", 0) * self.cost_multiplier) or None
        # listCents oficial: precio público del PROVEEDOR para ESTA orden
        # (unitario × cantidad; docs: «listCents for an order of your own»).
        list_cents = (list_unit * int(quantity)) if list_unit else None
        # v1.6.10 (modelo monetario oficial): la cotización de la clave de
        # reventa SIEMPRE dice both figures (yourCostCents + amountCents).
        # CON cabecera de cliente: amountCents = precio de PANEL (lo que ese
        # cliente paga). SIN cabecera: amountCents = precio propio de la
        # orden (= listCents). marginCents es la diferencia.
        if reseller_customer_id:
            amount_cents = self._customer_unit_cents(product_id, country=country, period_days=period_days) * int(quantity)
        else:
            amount_cents = list_cents
        margin = (amount_cents - total_cost) if amount_cents is not None else None
        return ProviderQuote(
            product_id=product_id,
            quantity=int(quantity),
            total_cents=total_cost,
            unit_cents=unit,
            amount_cents=amount_cents,
            list_cents=list_cents,
            margin_cents=margin,
            billing_type=door.get("billing"),
            currency="USD",
            raw={
                "productId": product_id,
                "quantity": int(quantity),
                "currency": "USD",
                "amountCents": amount_cents,
                "unitPriceCents": unit,
                "billingType": door.get("billing"),
                "yourCostCents": total_cost,
                "listCents": list_cents,
                "marginCents": margin,
                "note": "yourCostCents is debited from your balance; amountCents is what the customer pays",
                "resellerCustomer": reseller_customer_id,
            },
        )

    async def price_list(self, product_id: str, *, country: str = "USA", period_days: int | None = None) -> PriceList:
        """GET /price-list con la forma oficial (lines/countries/periods/partner)."""
        door = self.price_door.get(product_id)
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
        door = self.price_door.get(product_id)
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

    async def get_customer(self, reseller_customer_id: str) -> ProviderCustomerInfo:
        """GET /customer con la forma OFICIAL (envolvente "customer")."""
        if reseller_customer_id in self.credit_read_override:
            credit = int(self.credit_read_override[reseller_customer_id])
        else:
            credit = self._customer_credit.get(reseller_customer_id, 0)
        return ProviderCustomerInfo(
            external_id=reseller_customer_id,
            label=None,
            contact_email=None,
            credit_cents=int(credit),
            raw={
                "externalId": reseller_customer_id,
                "label": None,
                "contactEmail": None,
                "creditCents": int(credit),
                "createdAt": "2026-01-01T00:00:00+00:00",
                "lastSeenAt": None,
                "mock": True,
            },
        )

    async def list_orders(
        self, *, limit: int = 15, offset: int = 0, reseller_customer_id: str | None = None
    ) -> list[dict]:
        """GET /orders con la forma oficial (paginado, más nuevo primero)."""
        rows = []
        for oid, o in self._orders.items():
            if reseller_customer_id and o.get("customer") and o["customer"] != reseller_customer_id:
                continue
            rows.append({
                "orderId": oid,
                "productId": o.get("product_id"),
                "type": "PURCHASE",
                "status": o.get("status", "processing").upper() if o.get("status") == "PAYMENT" else o.get("status", "processing"),
                "quantityGb": float(o.get("quantity") or 0),
                "amountCents": o.get("amountCents"),
                "currency": "USD",
                "createdAt": "2026-01-01T00:00:00.000+00:00",
            })
        rows.reverse()
        return rows[offset : offset + max(1, int(limit))]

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
        if request_id in self.fail_next_credit_request:
            # El movimiento SÍ se aplica, pero la respuesta se pierde (500
            # después de aplicar) — el resultado real es desconocido para el
            # cliente. Fidelidad con «Crédito aplicado, respuesta perdida».
            self.fail_next_credit_request.discard(request_id)
            direction = "grant" if amount_cents >= 0 else "revoke"
            self._credit_movements[request_id] = {
                "amount_cents": amount_cents, "direction": direction, "customer": reseller_customer_id,
            }
            current = self._customer_credit.get(reseller_customer_id, 0) + amount_cents
            self._customer_credit[reseller_customer_id] = current
            raise HProxyError(
                "HProxy 500 (mock) [internal_error]: error interno tras aplicar el movimiento",
                status_code=500,
                code="internal_error",
                body={"error": "internal error", "code": "internal_error", "requestId": "mock-500"},
            )
        if request_id in self._credit_movements:
            # Semántica oficial: repetir el request_id responde 409
            # already_applied con la ENVOLVENTE oficial — la misma prosa
            # humana del incidente v1.6.9 en producción. TIPADO como la
            # produces el ERROR_MAP del cliente real.
            raise CreditAlreadyApplied(
                'HProxy 409 (mock) [already_applied]: This credit movement was already applied.',
                status_code=409,
                code="already_applied",
                body={
                    "error": "This credit movement was already applied.",
                    "code": "already_applied",
                    "requestId": f"mock-{request_id}",
                },
            )
        direction = "grant" if amount_cents >= 0 else "revoke"
        if direction == "revoke":
            current = self._customer_credit.get(reseller_customer_id, 0)
            if -amount_cents > current:
                raise HProxyError(
                    f"HProxy 409 (mock) [revoke_exceeds_credit]: revoke exceeds remaining credit ({current})",
                    status_code=409,
                    code="revoke_exceeds_credit",
                    body={
                        "error": f"The revoke exceeds the customer's remaining credit ({current} cents left).",
                        "code": "revoke_exceeds_credit",
                        "requestId": f"mock-{request_id}",
                    },
                )
        self._credit_movements[request_id] = {
            "amount_cents": amount_cents, "direction": direction, "customer": reseller_customer_id
        }
        current = self._customer_credit.get(reseller_customer_id, 0)
        current += amount_cents
        self._customer_credit[reseller_customer_id] = current
        return {
            "customer": {
                "externalId": reseller_customer_id,
                "label": None,
                "contactEmail": None,
                "creditCents": current,
                "mock": True,
            },
            "mock": True,
        }

    async def revoke_customer_credit(
        self,
        amount_cents: int,
        request_id: str,
        reseller_customer_id: str,
        *,
        note: str | None = None,
    ) -> dict:
        if int(amount_cents) <= 0:
            raise ValueError("La reversión requiere un importe positivo")
        return await self.grant_customer_credit(
            -int(amount_cents), request_id, reseller_customer_id, note=note
        )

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
        # Idempotencia oficial: la misma clave CONVERGE a la misma orden.
        if idempotency_key in self._idempotency_seen:
            oid = self._idempotency_seen[idempotency_key]
            return self._order_result(oid)
        if idempotency_key in self.duplicate_keys:
            raise self._err(
                409, "duplicate",
                "This Idempotency-Key was already used with a different body.",
            )
        if self.fail_order_attempts > 0:
            self.fail_order_attempts -= 1
            raise self._err(500, "internal_error", "Simulated provider failure")
        if self.fail_malformed_attempts > 0:
            self.fail_malformed_attempts -= 1
            # Cuerpo SIN envolvente oficial: HTML crudo, sin «code».
            raise HProxyError(
                "HProxy 502 (mock) [sin-codigo]: <html>502 Bad Gateway</html>",
                status_code=502,
                code="",
                body={"raw": "<html>502 Bad Gateway</html>"},
            )
        if self.fail_next_order:
            self.fail_next_order = False
            raise self._err(500, "internal_error", "Simulated provider failure")

        product = await self.get_product(product_id)
        if product is None:
            raise self._err(409, "product_unavailable",
                            f"Product {product_id} is not orderable", exc_cls=ProductUnavailable)

        customer_unit = self._customer_unit_cents(
            product_id, country=country or "USA", period_days=period_days or 30
        )
        order_amount = customer_unit * int(quantity)   # amountCents (crédito del cliente)
        cost = self._unit_cost_cents(
            product_id, country=country or "USA", period_days=period_days or 30
        ) * int(quantity)                              # yourCostCents (nuestro balance)

        # 409 price_changed OFICIAL: expected_amount_cents ≠ precio vigente.
        # Nada se cobra y NO se crea orden; el cuerpo lleva el nuevo
        # amountCents / unitPriceCents / quantity (docs/errors oficiales).
        if (
            product_id in self.price_changed_on
            and idempotency_key not in self._price_changed_seen
        ):
            self._price_changed_seen.add(idempotency_key)
            new_unit = int(self.price_changed_on[product_id])
            self.price_door[product_id]["customer"] = new_unit  # pasa a ser el vigente
            new_amount = new_unit * int(quantity)
            raise ProviderPriceChanged(
                "HProxy 409 (mock) [price_changed]: The order sent an expected_amount_cents "
                "that no longer matches the price. Nothing was charged.",
                status_code=409,
                code="price_changed",
                body={
                    "error": "The order sent an `expected_amount_cents` that no longer matches "
                             "the price. Nothing was charged; the body carries the current "
                             "`amountCents`, `unitPriceCents` and `quantity`.",
                    "code": "price_changed",
                    "requestId": "mock-price-changed",
                    "amountCents": new_amount,
                    "unitPriceCents": new_unit,
                    "quantity": int(quantity),
                },
            )

        # 402 oficial: el crédito del cliente es corto (la orden corre como
        # él y gasta SU crédito a precios de panel) — «Nothing half-charges».
        if reseller_customer_id:
            credit = self._customer_credit.get(reseller_customer_id, 0)
            if credit < order_amount:
                raise self._err(
                    402, "customer_credit_insufficient",
                    f"Customer credit is short ({credit} of {order_amount} cents).",
                    exc_cls=CustomerCreditInsufficient,
                )
        if self.balance_cents < cost:
            raise self._err(
                402, "reseller_balance_insufficient",
                "Reseller balance is short.",
                exc_cls=InsufficientResellerBalance,
            )

        if self.fail_uncertain:
            # Resultado desconocido: la orden SÍ se crea remotamente pero el
            # cliente no recibe la respuesta (timeout).
            oid = f"ord_{uuid.uuid4().hex[:16]}"
            self._idempotency_seen[idempotency_key] = oid
            self._orders[oid] = {
                "id": oid, "status": "processing", "product_id": product_id,
                "quantity": quantity, "customer": reseller_customer_id,
            }
            raise HProxyError("Timeout simulado con resultado desconocido", status_code=None, code="timeout")

        # Transacción única oficial: crédito del cliente (amountCents) +
        # balance del revendedor (yourCostCents) — nada a medias.
        self.balance_cents -= cost
        if reseller_customer_id:
            self._customer_credit[reseller_customer_id] = (
                self._customer_credit.get(reseller_customer_id, 0) - order_amount
            )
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
            "amountCents": order_amount,
            "chargeCents": cost,
            "expected_amount_cents": expected_amount_cents,
            "idempotency_key": idempotency_key,
        }
        if product.shape == "per_gb":
            self._plans[f"pln_{oid[-12:]}"] = {
                "id": f"pln_{oid[-12:]}",
                "productId": product_id,
                "orderId": oid,
                "quantity": quantity,
                "gbUsed": 0.0,
                "gbLeft": float(quantity),
                "customer": reseller_customer_id,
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
        self, plan_id: str, *, count: int, country: str | None = None,
        sticky_minutes: int | None = None,
        reseller_customer_id: str | None = None,
    ) -> dict:
        """POST /plans/{id}/generate (mock fiel al contrato oficial).

        Todos los campos son opcionales: sin `country` la rotación es global
        y sin `stickyMinutes` la línea es ROTATIVA (v1.6.11)."""
        if plan_id not in self._plans:
            raise HProxyError(f"Plan no encontrado en mock: {plan_id}", status_code=404)
        zone = (country or "global").lower()
        lines = [f"demo-{zone}-{i}.demo.hjproxy.local:8080:user{i}:pass{i}" for i in range(1, count + 1)]
        return {
            "mock": True, "lines": lines, "planId": plan_id,
            "country": country, "stickyMinutes": sticky_minutes,
        }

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
        amount = o.get("amountCents")
        charge = o.get("chargeCents")
        return ProviderOrderResult(
            order_id=order_id,
            status=o["status"],
            status_is_final=o["status"] in {"completed", "failed", "refunded", "cancelled"},
            amount_cents=amount if amount is not None else charge,
            total_cents=amount if amount is not None else charge,
            charge_cents=charge,
            raw={"mock": True, "idempotency_key": o.get("idempotency_key")},
        )
