"""Cliente HTTP de NOWPayments (httpx) — API v1 oficial.

Endpoints usados (documentación oficial https://nowpayments.io/help/api,
artículo «API and endpoint description» + colección oficial de Postman):
- POST /invoice            — crear factura alojada (x-api-key)
- POST /payment            — crear pago directo: devuelve payment_id + pay_address
- GET  /payment/{id}       — estado del pago (fuente de verdad para verificación)
- GET  /min-amount         — importe mínimo del par currency_from→currency_to
- GET  /merchant/coins     — monedas habilitadas del comercio (sondeo read-only)

Verificado contra la API real (v1.2.0, sondas de solo lectura sin clave):
- GET /v1/merchant/coins existe y exige clave (403 INVALID_API_KEY sin ella).
- GET /v1/merchant/crypto-currencies NO existe (404 «Endpoint not found») —
  fue la causa del 404 del botón «Probar credenciales».
- GET /v1/invoice/{id} NO existe (404 en ambos entornos): el estado de una
  factura alojada solo se conoce por IPN (payment_id) o por GET /payment/{id}.

Autenticación: header x-api-key. Entornos SEPARADOS con claves propias:
sandbox https://api-sandbox.nowpayments.io/v1 · producción
https://api.nowpayments.io/v1 (una clave de un entorno no existe en el otro).
"""

from __future__ import annotations

import logging

import httpx

from app.integrations.nowpayments.schemas import (
    NpCurrencies,
    NpError,
    NpInvoice,
    NpMinAmount,
    NpParseError,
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
        # v1.4.0 (BUG-04): el JSON se devuelve TAL CUAL (dict, lista o escalar).
        # Antes las respuestas tipo array se envolvían en {"raw": [...]}, lo que
        # volvía MUERTO el fallback de lista plana de get_merchant_currencies:
        # los endpoints de monedas pueden responder array plano.
        return resp.json()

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
    ) -> NpInvoice:
        """POST /v1/invoice — SOLO campos oficiales (v1.6.1).

        La API real respondía 400 «fixed_rate is not allowed»: ese campo NO
        existe en Create Invoice (la documentación oficial define
        `is_fixed_rate`/`is_fee_paid_by_user`, no aplicados aquí: congelan la
        tasa solo 10 minutos y la moneda se elige en la página alojada).
        """
        body: dict = {
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "order_id": order_id,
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
        if not isinstance(data, dict):
            raise NpError(f"Respuesta inesperada de POST /invoice (no es objeto JSON): {str(data)[:120]}")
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

    async def create_payment(
        self,
        *,
        price_amount: float,
        price_currency: str = "usd",
        pay_currency: str,
        order_id: str,
        order_description: str | None = None,
        ipn_callback_url: str | None = None,
    ) -> NpPayment:
        """POST /payment — pago directo (endpoint oficial; sin uso desde
        v1.6.0: la factura alojada es el único formato de pago).

        A diferencia de la factura alojada, la respuesta incluye payment_id y
        pay_address: el pago se puede verificar por consulta (GET /payment/{id})
        SIN webhooks. v1.6.1: tampoco aquí se envía «fixed_rate» — no es un
        campo documentado de Create Payment.
        """
        body: dict = {
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "pay_currency": pay_currency,
            "order_id": order_id,
        }
        if order_description:
            body["order_description"] = order_description[:1024]
        if ipn_callback_url:
            body["ipn_callback_url"] = ipn_callback_url
        data = await self._request("POST", "/payment", json_body=body)
        if not isinstance(data, dict):
            raise NpError(f"Respuesta inesperada de POST /payment (no es objeto JSON): {str(data)[:120]}")
        pid = str(data.get("payment_id") or "")
        if not pid:
            raise NpError(f"Respuesta de creación de pago sin payment_id: {data}")
        return NpPayment(
            payment_id=pid,
            invoice_id=data.get("invoice_id") and str(data["invoice_id"]),
            payment_status=data.get("payment_status") or data.get("status"),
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

    async def list_payments_by_invoice(
        self, invoice_id: str, *, limit: int = 10
    ) -> list[NpPayment]:
        """v1.6.0: GET /v1/payment/?invoiceId={id} (parámetro oficial:
        «filtering payments by certain invoice ID»).

        Devuelve los pagos de una factura alojada, del más reciente al más
        antiguo. Es la vía de verificación SIN IPN: cuando el cliente elige
        la criptomoneda en la página de NOWPayments se crea el pago y esta
        consulta lo localiza sin esperar el webhook.
        """
        params = {
            "invoiceId": str(invoice_id),
            "limit": max(1, min(int(limit), 500)),
            "sortBy": "created_at",
            "orderBy": "desc",
            "page": 0,
        }
        data = await self._request("GET", "/payment/", params=params)
        rows = []
        if isinstance(data, dict):
            rows = data.get("data") or []
        elif isinstance(data, list):
            rows = data
        out: list[NpPayment] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            out.append(
                NpPayment(
                    payment_id=str(row.get("payment_id") or "") or None,
                    invoice_id=row.get("invoice_id") and str(row["invoice_id"]),
                    payment_status=row.get("payment_status"),
                    status=row.get("payment_status"),
                    price_amount=row.get("price_amount"),
                    price_currency=row.get("price_currency"),
                    pay_amount=row.get("pay_amount"),
                    pay_currency=row.get("pay_currency"),
                    actually_paid=row.get("actually_paid"),
                    outcome_amount=row.get("outcome_amount"),
                    outcome_currency=row.get("outcome_currency"),
                    order_id=row.get("order_id"),
                    raw=row,
                )
            )
        return out

    async def get_invoice(self, invoice_id: str) -> NpPayment:  # pragma: no cover
        """ELIMINADO (v1.2.0): GET /v1/invoice/{id} no existe en la API real
        (404 «Endpoint not found» en ambos entornos, verificado 2026-11-30).
        El estado de una factura alojada se conoce por IPN (payment_id),
        por GET /payment/?invoiceId={id} (v1.6.0) y se verifica con
        GET /payment/{payment_id}."""
        raise NpError(
            "NOWPayments: GET /invoice/{id} no existe en la API real (v1.2.0); "
            "usa GET /payment/{payment_id}",
            status_code=404,
        )

    async def get_payment(self, payment_id: str) -> NpPayment:
        data = await self._request("GET", f"/payment/{payment_id}")
        if not isinstance(data, dict):
            raise NpError(f"Respuesta inesperada de GET /payment/{payment_id}: {str(data)[:120]}")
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
        """GET /min-amount — importe mínimo del par (verificado: exige clave).

        `min_amount` viene expresado en `currency_from` (la moneda de origen
        del par cotizado): con usd→cripto es un importe en USD, que NUNCA se
        mezcla con la cantidad en criptomoneda que paga el cliente.
        """
        data = await self._request(
            "GET", "/min-amount", params={"currency_from": currency_from, "currency_to": currency_to}
        )
        if not isinstance(data, dict):
            raise NpError(f"Respuesta inesperada de min-amount (no es objeto JSON): {str(data)[:120]}")
        min_amount = data.get("min_amount")
        if min_amount is None:
            raise NpError(f"Respuesta de min-amount sin min_amount: {data}")
        try:
            value = float(min_amount)
        except (TypeError, ValueError) as exc:
            raise NpError(f"Respuesta de min-amount con valor no numérico: {data}") from exc
        return NpMinAmount(min_amount=value, currency_from=currency_from, currency_to=currency_to)

    # Claves de lista de monedas reconocidas, por orden de preferencia:
    # - "currencies"          → forma oficial de GET /v1/currencies (público),
    #                           verificada en vivo (v1.4.0).
    # - "selectedCurrencies"  → forma REAL de GET /merchant/coins con clave
    #                           (respuesta autenticada del comercio, v1.4.1):
    #                           {"selectedCurrencies": ["TRVL", "USDCARC20", …]}.
    # - "coins"               → tolerante.
    CURRENCY_LIST_KEYS = ("currencies", "selectedCurrencies", "coins")

    @staticmethod
    def _extract_currency_list(data: object, *, source: str) -> list[str]:
        """Extrae una lista de monedas de las formas REALES de la API.

        Formas reconocidas:
        - {"selectedCurrencies": [...]} — GET /merchant/coins autenticado
          (v1.4.1, respuesta real del comercio; valores en MAYÚSCULAS).
        - {"currencies": [...]}          — GET /currencies público (verificado
          en vivo: TODO en minúsculas).
        - {"coins": [...]}               — tolerante.
        - ["btc", ...]                   — array plano.
        Los elementos pueden ser strings u objetos {currency|code}.

        Normalización de caja: TODO se normaliza a minúsculas — la convención
        EXCLUSIVA de la API (la lista pública real está 100% en minúsculas y las
        formas canónicas verificadas en vivo son usdcarc20, usdtarc20, chiparb,
        asterbsc, okb…). La identificación de la red NO se pierde: la red viaja
        en el sufijo del identificador (usdCARC20 → usdcarc20 conserva ARC20;
        usdtOPBNB → usdtopbnb conserva opbnb) y `currency_label` la muestra.

        Distinción crítica (BUG-04/v1.4.1): una lista VACÍA se devuelve tal
        cual (vacío real del comercio); una forma NO reconocida lanza
        NpParseError citando las claves recibidas — distinguible del error
        HTTP/autenticación (NpError con estado) y del error de red. Antes un
        fallo de interpretación se diagnosticaba como red caída.
        """
        if isinstance(data, dict):
            items = None
            for key in NowPaymentsClient.CURRENCY_LIST_KEYS:
                if data.get(key) is not None:
                    items = data.get(key)
                    break
        elif isinstance(data, list):
            items = data
        else:
            raise NpParseError(
                f"{source}: respuesta con forma no reconocida (no es objeto ni lista): {str(data)[:120]}"
            )
        if items is None:
            keys = ", ".join(sorted(data.keys())) if isinstance(data, dict) else ""
            raise NpParseError(
                f"{source}: objeto sin lista de monedas reconocible. Claves recibidas: "
                f"[{keys or '—'}] — se esperaba una de: "
                + ", ".join(NowPaymentsClient.CURRENCY_LIST_KEYS)
            )
        if not isinstance(items, (list, tuple)):
            raise NpParseError(
                f"{source}: la lista de monedas no es un array (forma no reconocida): {str(data)[:120]}"
            )
        out: list[str] = []
        for it in items:
            if isinstance(it, str):
                out.append(it.strip().lower())
            elif isinstance(it, dict):
                coin = it.get("currency") or it.get("code")
                if coin:
                    out.append(str(coin).strip().lower())
        return out

    async def get_merchant_currencies(self) -> NpCurrencies:
        """GET /merchant/coins — monedas habilitadas DEL comercio (con clave).

        v1.2.0: la ruta oficial es /merchant/coins (la anterior
        /merchant/crypto-currencies responde 404 «Endpoint not found»).
        Verificado en vivo (v1.4.0): sin clave responde 403 INVALID_API_KEY.
        v1.4.1 — forma REAL autenticada (respuesta del comercio en producción):
            {"selectedCurrencies": ["TRVL", "USDCARC20", "CHIPARB", …]}
        Se reconocen también {"currencies": [...]}, {"coins": [...]} y array
        plano. Los valores llegan en MAYÚSCULAS y se normalizan a minúsculas
        (convención canónica de la API, verificada en vivo) sin perder la red
        del sufijo (USDCARC20 → usdcarc20 → «USDC (ARC20)»).
        Una lista vacía es un vacío REAL del comercio (las monedas se habilitan
        en el panel de NOWPayments, Coin settings); un error HTTP (autenticación)
        lanza NpError con su estado; una forma desconocida lanza NpParseError.
        """
        data = await self._request("GET", "/merchant/coins")
        coins = self._extract_currency_list(data, source="/merchant/coins")
        return NpCurrencies(currencies=coins, raw=data if isinstance(data, dict) else {"list": True})

    async def get_currencies(self) -> NpCurrencies:
        """GET /currencies — monedas GENERALES de la pasarela (público).

        Verificado en vivo (v1.4.0): responde {"currencies": [...]} SIN
        clave (endpoint público). Se usa para distinguir «la API vive pero el
        comercio no tiene monedas» de «la API no responde». Los identificares
        llevan la red embebida (usdtbsc, usdterc20, usdtton, ethbsc…): moneda
        y red identificadas en un solo valor oficial.
        """
        data = await self._request("GET", "/currencies")
        coins = self._extract_currency_list(data, source="/currencies")
        return NpCurrencies(currencies=coins, raw=data if isinstance(data, dict) else {"list": True})

    @classmethod
    async def probe_auth(cls, api_key: str, base_url: str) -> dict:
        """Sondeo de autenticación de SOLO LECTURA contra un entorno dado.

        No crea facturas ni pagos: consulta GET /merchant/coins. Devuelve
        {"ok": bool, "http_status": int|None, "error": str} para que el
        diagnóstico pueda comparar ambos entornos con la misma clave y
        detectar el desajuste clave↔entorno (la causa del 403).
        """
        probe = cls(api_key, base_url)
        try:
            await probe.get_merchant_currencies()
            return {"ok": True, "http_status": 200, "error": ""}
        except NpError as exc:
            return {"ok": False, "http_status": exc.status_code, "error": str(exc)[:200]}
        finally:
            await probe.aclose()
