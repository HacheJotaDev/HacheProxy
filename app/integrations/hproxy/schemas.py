"""Esquemas Pydantic para la API de HProxy.

Campos basados en la documentación oficial (https://hproxy.com/docs/proxy-api).
Las respuestas se guardan crudas en JSONB; el parsing es tolerante para no
romper si el proveedor añade campos.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ProviderProduct(BaseModel):
    """Producto del catálogo del proveedor."""

    model_config = {"extra": "allow"}

    product_id: str
    name: str | None = None
    family: str | None = None          # residential, isp, ipv4, ipv6, datacenter, mobile...
    description: str | None = None
    shape: str = "per_gb"              # per_gb | per_ip | tier
    unit: str = "GB"
    state: str | None = None           # active | parked | retired
    available: bool = True
    # Campo oficial botShelf (spec): «si el producto pertenece al estante del
    # bot de Telegram (el nuestro y el de cada socio)». False = no vendible
    # en este bot. Aditivo 2026-08-20: ausente = True (compatibilidad).
    bot_shelf: bool = True
    # Campo oficial allowedQuantities: tamaños de pack fijos (si aplica).
    allowed_quantities: list[int] = Field(default_factory=list)
    min_quantity: int = 1
    max_quantity: int | None = None
    # v1.4.0 (BUG-01): tri-state del costo unitario en céntimos.
    # - int  → costo verificado (yourCostCents del price door: /price o
    #   /price-list; el objeto «price» de /products también puede traerlo).
    # - None → PENDIENTE DE VERIFICAR. La spec (ProductDto) NO define ningún
    #   campo de coste en el nivel superior del producto: buscar «yourCostCents»
    #   arriba y tomar 0 al no encontrarlo fue la causa de los $0.00.
    #   Un coste desconocido NUNCA se interpreta como 0: el producto no se
    #   comercializa hasta verificarse contra el proveedor.
    cost_cents: int | None = None
    # Precio público del proveedor (listCents: «our own price»), si llega.
    list_cents: int | None = None
    currency: str = "USD"
    cost_is_final_resale: bool = False  # yourCostCents = costo negociado; el recargo se aplica encima
    raw: dict = Field(default_factory=dict)


class PriceListLine(BaseModel):
    """Línea de GET /products/{id}/price-list (productos por dirección).

    Campos oficiales (docs): cada línea lleva `listCents` (su precio para la
    orden) y `available` (false si ese periodo está agotado). En clave de
    reventa añade `yourCostCents` (lo que nos debit), `customerCents` (lo que
    paga el cliente) y `marginCents`; `partner` declara descuento, markup y
    si el producto está en tu catálogo.
    """

    model_config = {"extra": "allow"}

    country: str | None = None
    period_days: int | None = None
    carrier: str | None = None
    service: str | None = None
    rotation: str | None = None
    list_cents: int | None = None
    your_cost_cents: int | None = None
    customer_cents: int | None = None
    margin_cents: int | None = None
    available: bool = True
    raw: dict = Field(default_factory=dict)


class PriceList(BaseModel):
    """Respuesta de GET /products/{id}/price-list?country=XXX.

    `lines[]` (una por periodo; móvil: una por carrier/servicio/rotación por
    periodo), `countries[]` (todos los países a la venta; móvil añade
    `periods[]`). Los productos por GB o por tier responden 400 no_price_list.
    """

    model_config = {"extra": "allow"}

    lines: list[PriceListLine] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    periods: list[int] = Field(default_factory=list)
    partner: dict = Field(default_factory=dict)
    raw: dict = Field(default_factory=dict)


class CostReportRow(BaseModel):
    """Fila del informe de costos comerciales (solo lectura, BUG-02).

    Cada campo viene del proveedor o de la base sincronizada; el informe
    nunca rellena valores estimados: lo desconocido viaja como None.
    """

    provider_product_id: str
    name: str | None = None
    unit: str = "GB"
    shape: str = "per_gb"
    state: str | None = None
    available: bool = False
    min_quantity: int = 1
    max_quantity: int | None = None
    allowed_quantities: list[int] = Field(default_factory=list)
    cost_cents: int | None = None      # yourCostCents verificado (None = pendiente)
    list_cents: int | None = None      # listCents (precio público del proveedor)
    currency: str = "USD"
    verified_at: str | None = None     # ISO de la última verificación del coste
    variations: list[PriceListLine] = Field(default_factory=list)  # país/período cuando aplica
    error: str | None = None           # fallo de verificación, si lo hubo


class ProviderQuote(BaseModel):
    """Cotización server-authoritative de una orden (GET /products/{id}/price).

    Docs oficiales: en clave de reventa la respuesta dice `yourCostCents`
    (lo que nos debit por una orden de un cliente), `amountCents` (lo que
    ese cliente paga), `marginCents` (la diferencia), `listCents` (su propio
    precio) y `note` (cuál es cuál); la spec OpenAPI añade `unitPriceCents`
    y `billingType`. Sin X-Reseller-Customer-Id cotizamos NUESTRO coste.
    El importe cobrado siempre viene de este price door (nunca del objeto
    «price» del listado, cuyo formato no publica la spec).
    """

    model_config = {"extra": "allow"}

    product_id: str
    quantity: int
    total_cents: int              # yourCostCents: nuestro coste TOTAL para `quantity`
    unit_cents: int | None = None     # unitPriceCents: coste por unidad
    amount_cents: int | None = None   # amountCents: lo que pagaría el cliente
    list_cents: int | None = None     # listCents: precio público del proveedor
    billing_type: str | None = None    # billingType (payg, subscription, ...)
    currency: str = "USD"
    raw: dict = Field(default_factory=dict)


class ProviderOrderResult(BaseModel):
    """Resultado de crear/consultar una orden en el proveedor."""

    model_config = {"extra": "allow"}

    order_id: str
    status: str                        # p.ej. completed / processing / failed
    status_is_final: bool = False
    total_cents: int | None = None
    raw: dict = Field(default_factory=dict)


class ProviderPlan(BaseModel):
    """Plan activo del cliente (productos per-GB: la fuente de las líneas)."""

    model_config = {"extra": "allow"}

    plan_id: str
    product_id: str | None = None
    order_id: str | None = None
    quantity: int | None = None
    gb_used: float | None = None
    gb_left: float | None = None
    raw: dict = Field(default_factory=dict)


class ProviderBalance(BaseModel):
    model_config = {"extra": "allow"}

    balance_cents: int
    currency: str = "USD"
    raw: dict = Field(default_factory=dict)


class MeInfo(BaseModel):
    """GET /api/v1/me — la cuenta actuante + los scopes de la clave.

    v1.2.0: la spec oficial lo describe como la comprobación canónica de
    «¿está viva mi clave?» (acepta cualquier clave válida, sin requisito de
    scope). Muestra los permisos concedidos: el flujo de reventa necesita
    `buy` y `act_as_reseller_customer`.
    """

    model_config = {"extra": "allow"}

    user_id: str
    email: str | None = None
    scopes: list[str] = Field(default_factory=list)
    daily_spend_cap_cents: int | None = None
    raw: dict = Field(default_factory=dict)


class HProxyError(Exception):
    """Error de la API de HProxy con código legible."""

    def __init__(self, message: str, status_code: int | None = None, code: str | None = None):
        self.status_code = status_code
        self.code = code or ""
        super().__init__(message)


class InsufficientResellerBalance(HProxyError):
    """402 reseller_balance_insufficient / insufficient_balance — balance corto.

    Códigos oficiales 402 (spec /api/v1/openapi.json): `insufficient_balance`
    (monedero propio corto), `key_spend_cap_reached` (tope diario de la
    clave), `reseller_balance_insufficient` (balance del socio corto — nada
    que el cliente pueda arreglar) y `customer_credit_insufficient` (el
    crédito del cliente final es corto — el cliente recarga).
    """


class ProductUnavailable(HProxyError):
    """409 product_unavailable — producto aparcado o fuera del estante del bot."""


class ProviderPriceChanged(HProxyError):
    """409 price_changed — el precio se movió; NO se cobró nada.

    La respuesta lleva el nuevo `amountCents` (spec oficial). El pedido debe
    volver a cotizarse.
    """

