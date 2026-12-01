"""Esquemas Pydantic para NOWPayments (API v1).

Basado en la documentación oficial (https://nowpayments.io/api y su referencia
Postman). Parsing tolerante: los payloads se guardan crudos en webhook_events.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class NpInvoice(BaseModel):
    """Respuesta de POST /v1/invoice (campos conocidos; extra permitido)."""

    model_config = {"extra": "allow"}

    invoice_id: str
    invoice_url: str | None = None
    order_id: str | None = None
    price_amount: float | None = None
    price_currency: str | None = None
    pay_currency: str | None = None
    status: str | None = None
    created_at: str | None = None
    expiration_estimate_date: str | None = None
    raw: dict = Field(default_factory=dict)


class NpPayment(BaseModel):
    """Respuesta de GET /v1/payment/{id} o GET /v1/invoice/{id}."""

    model_config = {"extra": "allow"}

    payment_id: str | None = None
    invoice_id: str | None = None
    payment_status: str | None = None
    status: str | None = None
    price_amount: float | None = None
    price_currency: str | None = None
    pay_amount: float | None = None
    pay_currency: str | None = None
    actually_paid: float | None = None
    outcome_amount: float | None = None
    outcome_currency: str | None = None
    order_id: str | None = None
    raw: dict = Field(default_factory=dict)

    @property
    def effective_status(self) -> str:
        return (self.payment_status or self.status or "unknown").lower()


class NpMinAmount(BaseModel):
    model_config = {"extra": "allow"}

    min_amount: float
    currency_from: str | None = None
    currency_to: str | None = None


class NpCurrencies(BaseModel):
    """GET /currencies y GET /merchant/coins.

    v1.4.0 (BUG-04): la respuesta oficial es {"currencies": [...]} (verificado
    contra la API real sin clave), pero el cliente tolera también lista plana
    u objetos con currency/code. `raw` conserva la forma original recibida
    para diagnóstico: una lista VACÍA real nunca se confunde con un fallo.
    """

    model_config = {"extra": "allow"}

    currencies: list[str] = Field(default_factory=list)
    raw: dict = Field(default_factory=dict)


class NpError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


class NpAuthError(NpError):
    """v1.6.6 (BUG-01): rechazo de AUTENTICACIÓN en un endpoint protegido.

    Cubre los dos casos que antes se presentaban como un NpError genérico:
    - HTTP 401/403 del endpoint (p. ej. GET /v1/payment/ sin Bearer JWT: la
      API real responde «Authorization header is empty»).
    - v1.6.8: la tienda ya NO usa endpoints que exijan JWT (ni guarda
      credenciales del panel); la clase conserva su papel para 401/403 de
      cualquier endpoint protegido (GET /v1/payment/{id}, /merchant/coins).
    La distinción importa (BUG-03): un rechazo de autenticación NO es
    «ausencia de actividad de pago»; el cliente debe ver una advertencia de
    verificación fallida, nunca «todavía no consta actividad de pago».
    """


class NpParseError(NpError):
    """v1.4.1: la respuesta llegó (HTTP 200) pero su FORMA no se entiende.

    Distinción crítica (BUG-04/1.4.1): NO es un error de red ni de
    autenticación — la API respondió; el JSON no coincide con ninguna forma
    conocida. Sin esta distinción, un fallo de interpretación se diagnosticaba
    como «red caída» y el panel llegaba a informar «0 monedas» cuando en
    realidad había un error de lectura (monedas existentes pero ilegibles).
    """

    def __init__(self, message: str):
        super().__init__(message, status_code=None)
