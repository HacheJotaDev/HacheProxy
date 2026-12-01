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

    Docs oficiales (v1.6.10, spec OpenAPI + /docs/proxy-api/products):
    en clave de reventa la respuesta trae CUATRO importes DISTINTOS que
    jamás se mezclan:
    - `yourCostCents`: lo que nos debita NUESTRO balance de revendedor.
    - `amountCents`: lo que paga el cliente final (nuestro precio de panel;
      es el `expected_amount_cents` EXACTO que exige POST /orders).
    - `marginCents`: la diferencia amountCents − yourCostCents.
    - `listCents`: el precio público del propio HProxy.
    Sin X-Reseller-Customer-Id la cotización sirve para VERIFICAR EL COSTE;
    el importe de la orden se cotiza SIEMPRE con la cabecera del cliente
    (el pedido corre como él y gasta SU crédito a nuestros precios).
    """

    model_config = {"extra": "allow"}

    product_id: str
    quantity: int
    total_cents: int              # yourCostCents: nuestro coste TOTAL para `quantity`
    unit_cents: int | None = None     # unitPriceCents: coste por unidad
    amount_cents: int | None = None   # amountCents: lo que paga el cliente (panel)
    list_cents: int | None = None     # listCents: precio público del proveedor
    margin_cents: int | None = None   # marginCents: amountCents − yourCostCents
    billing_type: str | None = None    # billingType (payg, subscription, ...)
    currency: str = "USD"
    raw: dict = Field(default_factory=dict)

    @property
    def order_amount_cents(self) -> int | None:
        """Importe comercial que cobrará POST /orders al crédito del cliente.

        Fuente autoritativa: amountCents de la cotización CON la cabecera
        del cliente. Nunca el coste ni el precio de venta propio.
        """
        return self.amount_cents


class ProviderCustomerInfo(BaseModel):
    """Cliente final nombrado (GET /customer — spec oficial de reventa).

    `creditCents` es el crédito que el cliente aún puede gastar a NUESTROS
    precios: la lectura documentada para verificar saldo (diagnóstico y
    cálculo del faltante antes de abonar).
    """

    model_config = {"extra": "allow"}

    external_id: str
    label: str | None = None
    contact_email: str | None = None
    credit_cents: int | None = None
    raw: dict = Field(default_factory=dict)


class ProviderOrderResult(BaseModel):
    """Resultado de crear/consultar una orden en el proveedor.

    v1.6.10: la respuesta oficial documentada es
    `{orderId, amountCents, currency, status}` (201 de POST /orders).
    `amountCents` es el importe COMERCIAL de la orden (lo que se debita del
    crédito del cliente a nuestros precios de panel) — NO es el coste del
    revendedor (yourCostCents), que se obtiene de la cotización y viaja
    aparte. `charge_cents` solo se conserva como diagnóstico si el proveedor
    lo enviara (campo documentado únicamente en el 402 con payUrl).
    """

    model_config = {"extra": "allow"}

    order_id: str
    status: str                        # p.ej. completed / processing / failed
    status_is_final: bool = False
    amount_cents: int | None = None    # amountCents oficial (importe comercial)
    total_cents: int | None = None     # compat: amountCents (o chargeCents legado)
    charge_cents: int | None = None    # diagnóstico: solo en 402 con payUrl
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
    """Error de la API de HProxy con código legible.

    v1.6.10 (BUG-03/BUG-07, envolvente oficial verificada en /docs/errors y
    llms-full): TODO error de /api/v1 responde
    `{"error": <texto humano>, "code": <código máquina>, "requestId": ...}`.
    El código máquina vive en `code`; `error` es prosa para humanos. Tratar
    `error` como código fue la causa de que `price_changed` y
    `already_applied` nunca se reconocieran en producción.
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        code: str | None = None,
        body: dict | None = None,
    ):
        self.status_code = status_code
        self.code = code or ""
        self.body = body if isinstance(body, dict) else {}
        super().__init__(message)


class ProviderAuthError(HProxyError):
    """401 unauthorized / 403 account_blocked·ip_not_allowed — clave o cuenta.

    Problema de CONFIGURACIÓN del revendedor (clave revocada, cuenta
    bloqueada, IP no permitida): nada lo resuelve reintentando; requiere
    intervención del dueño en el panel.
    """


class RateLimitedError(HProxyError):
    """429 — límite de tasa; el encabezado Retry-After indica la espera."""

    def __init__(self, message: str, retry_after: float | None = None, **kw):
        super().__init__(message, **kw)
        self.retry_after = retry_after


class InsufficientResellerBalance(HProxyError):
    """402 reseller_balance_insufficient / insufficient_balance — balance corto.

    Códigos oficiales 402 (spec /api/v1/openapi.json): `insufficient_balance`
    (monedero propio corto), `key_spend_cap_reached` (tope diario de la
    clave), `reseller_balance_insufficient` (balance del socio corto — nada
    que el cliente pueda arreglar) y `customer_credit_insufficient` (el
    crédito del cliente final es corto — se diagnostica y revisa; JAMÁS se
    le pide otro pago al cliente cuando el original ya fue verificado).
    """


class CustomerCreditInsufficient(HProxyError):
    """402 customer_credit_insufficient — el crédito del cliente final es corto.

    La orden (que corre COMO el cliente) debita SU crédito a nuestros
    precios de panel; si es corto, se rechaza sin cargo («Nothing
    half-charges»). Diagnóstico: leer GET /customer (creditCents) y comparar
    con el importe comercial; continuar desde la etapa pendiente con el
    abono idempotente — nunca pidiendo otro pago.
    """


class ProductUnavailable(HProxyError):
    """409 product_unavailable — producto aparcado o fuera del estante del bot."""


class CreditAlreadyApplied(HProxyError):
    """409 already_applied — el request_id YA se aplicó (semántica oficial).

    Docs oficiales PUT /customer/credit: «a repeat with the same id answers
    409 already_applied instead of moving the credit twice, so a retry is
    always safe». Es la señal IDEMPOTENTE de que el movimiento previamente
    intentado con ese request_id está aplicado: no es un fallo y no debe
    generarse un request_id nuevo para repetirlo.
    """


class RevokeExceedsCredit(HProxyError):
    """409 revoke_exceeds_credit — la reversión supera el crédito restante.

    La respuesta oficial nombra la cifra restante; se propaga para el
    diagnóstico administrativo (nunca se revoca a ciegas).
    """


class ProviderPriceChanged(HProxyError):
    """409 price_changed — el precio se movió; NO se cobró nada.

    Envolvente oficial (docs/errors): el cuerpo lleva el nuevo
    `amountCents`, `unitPriceCents` y `quantity`, y el `code` máquina es
    `price_changed`. Nada se cobró y NO se creó orden: se re-cotiza de
    forma autoritativa y se reintenta LIMITADO solo si el nuevo importe es
    compatible con el pedido ya pagado.
    """

    def __init__(self, message: str, **kw):
        super().__init__(message, **kw)
        body = self.body or {}
        self.new_amount_cents = self._int_or_none(body.get("amountCents"))
        self.new_unit_price_cents = self._int_or_none(body.get("unitPriceCents"))
        self.new_quantity = self._int_or_none(body.get("quantity"))

    @staticmethod
    def _int_or_none(v: object) -> int | None:
        if isinstance(v, bool) or v is None:
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

