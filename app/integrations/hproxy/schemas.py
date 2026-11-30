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
    # Costo unitario en céntimos (yourCostCents = tarifa negociada del revendedor)
    cost_cents: int = 0
    currency: str = "USD"
    cost_is_final_resale: bool = False  # yourCostCents = costo negociado; el recargo se aplica encima
    raw: dict = Field(default_factory=dict)


class ProviderQuote(BaseModel):
    """Cotización server-authoritative de una orden (GET /products/{id}/price)."""

    model_config = {"extra": "allow"}

    product_id: str
    quantity: int
    total_cents: int
    unit_cents: int | None = None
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

