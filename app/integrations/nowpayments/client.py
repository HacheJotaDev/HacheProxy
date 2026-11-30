"""Cliente HTTP de NOWPayments (httpx) — API v1 oficial.

Endpoints usados (documentación oficial https://nowpayments.io/api y referencia Postman):
- POST /invoice            — crear factura (x-api-key)
- GET  /invoice/{id}       — estado de la factura
- GET  /payment/{id}       — estado del pago (fuente de verdad para verificación)
- GET  /min-amount         — importe mínimo dinámico del par currency_from→currency_to
- GET  /merchant/crypto-currencies — criptos habilitadas para la cuenta comercial

Autenticación: header x-api-key. Sandbox: https://api-sandbox.nowpayments.io/v1.
"""

from __future__ import annotations

import logging

import httpx

from app.integrations.nowpayments.schemas import (
    NpCurrencies,
    NpError,
    NpInvoice,
    NpMinAmount,
    NpPayment,
)

logger = logging.getLogger(__name__)


class NowPaymentsClient:
    def __init__(self, api_key: str, base_url: str = "https://api.nowpayments.io/v1", timeout: float = 30.0):
        if not api_key:
            raise ValueError("NowPaymentsClient requiere NOWPAYMENTS_API_KEY")
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"x-api-key": api_key},
            timeout=timeout,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, *, params: dict | None = None, json_body: dict | None = None) -> dict:
        try:
            resp = await self._client.request(method, path, params=params, json=json_body)
        except httpx.HTTPError as exc:
            raise NpError(f"Error de conexión con NOWPayments: {exc}") from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json()
                message = detail.get("message") if isinstance(detail, dict) else str(detail)
            except Exception:
                message = resp.text[:200]
            raise NpError(f"NOWPayments {resp.status_code} en {method} {path}: {message}", status_code=resp.status_code)
        if not resp.content:
            return {}
        data = resp.json()
        return data if isinstance(data, dict) else {"raw": data}

    # ---------------- facturas ----------------

    async def create_invoice(
        self,
        *,
        price_amount: float,
        price_currency: str = "usd",
        order_id: str,
        order_description: str | None = None,
        ipn_callback_url: str | None = None,
        success_url: str | None = None,
        cancel_url: str | None = None,
        pay_currency: str | None = None,
        fixed_rate: bool = True,
    ) -> NpInvoice:
        body: dict = {
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "order_id": order_id,
            "fixed_rate": fixed_rate,
        }
        if pay_currency:
            body["pay_currency"] = pay_currency
        if order_description:
            body["order_description"] = order_description[:1024]
        if ipn_callback_url:
            body["ipn_callback_url"] = ipn_callback_url
        if success_url:
            body["success_url"] = success_url
        if cancel_url:
            body["cancel_url"] = cancel_url
        data = await self._request("POST", "/invoice", json_body=body)
        iid = str(data.get("id") or data.get("invoice_id") or "")
        if not iid:
            raise NpError(f"Respuesta de creación de factura sin id: {data}")
        return NpInvoice(
            invoice_id=iid,
            invoice_url=data.get("invoice_url"),
            order_id=data.get("order_id"),
            price_amount=data.get("price_amount"),
            price_currency=data.get("price_currency"),
            pay_currency=data.get("pay_currency"),
            status=data.get("status"),
            created_at=data.get("created_at"),
            expiration_estimate_date=data.get("expiration_estimate_date"),
            raw=data,
        )

    async def get_invoice(self, invoice_id: str) -> NpPayment:
        data = await self._request("GET", f"/invoice/{invoice_id}")
        return NpPayment(
            invoice_id=str(data.get("id") or invoice_id),
            payment_id=data.get("payment_id") and str(data["payment_id"]),
            status=data.get("status"),
            price_amount=data.get("price_amount"),
            price_currency=data.get("price_currency"),
            pay_amount=data.get("pay_amount"),
            pay_currency=data.get("pay_currency"),
            actually_paid=data.get("actually_paid"),
            outcome_amount=data.get("outcome_amount"),
            outcome_currency=data.get("outcome_currency"),
            order_id=data.get("order_id"),
            raw=data,
        )

    async def get_payment(self, payment_id: str) -> NpPayment:
        data = await self._request("GET", f"/payment/{payment_id}")
        return NpPayment(
            payment_id=str(data.get("payment_id") or payment_id),
            invoice_id=data.get("invoice_id") and str(data["invoice_id"]),
            payment_status=data.get("payment_status"),
            price_amount=data.get("price_amount"),
            price_currency=data.get("price_currency"),
            pay_amount=data.get("pay_amount"),
            pay_currency=data.get("pay_currency"),
            actually_paid=data.get("actually_paid"),
            outcome_amount=data.get("outcome_amount"),
            outcome_currency=data.get("outcome_currency"),
            order_id=data.get("order_id"),
            raw=data,
        )

    # ---------------- montos y monedas ----------------

    async def get_min_amount(self, currency_from: str = "usd", currency_to: str = "btc") -> NpMinAmount:
        data = await self._request(
            "GET", "/min-amount", params={"currency_from": currency_from, "currency_to": currency_to}
        )
        min_amount = data.get("min_amount")
        if min_amount is None:
            raise NpError(f"Respuesta de min-amount sin min_amount: {data}")
        return NpMinAmount(min_amount=float(min_amount), currency_from=currency_from, currency_to=currency_to)

    async def get_merchant_currencies(self) -> NpCurrencies:
        data = await self._request("GET", "/merchant/crypto-currencies")
        currencies = data.get("currencies") if isinstance(data, dict) else None
        if currencies is None and isinstance(data, list):
            currencies = data
        return NpCurrencies(currencies=[str(c) for c in (currencies or [])])
