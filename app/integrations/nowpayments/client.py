"""Cliente HTTP de NOWPayments (httpx) — API v1 oficial.

Endpoints usados (documentación oficial https://nowpayments.io/help/api,
artículo «API and endpoint description» + colección oficial de Postman y
SDK oficial Node.js github.com/NowPaymentsIO/nowpayments-sdk-nodejs):
- POST /invoice            — crear factura alojada (x-api-key): el cliente
                             elige LIBREMENTE la criptomoneda en la página de
                             NOWPayments («pay_currency» es OPCIONAL según la
                             documentación oficial y esta tienda NUNCA lo
                             envía: no se fija ninguna moneda, v1.6.8).
- POST /payment            — crear pago directo: devuelve payment_id + pay_address
                             (sin uso desde v1.6.0; sin uso también desde
                             v1.6.8 POST /invoice-payment, que EXIGE fijar
                             moneda — incompatible con la elección libre)
- GET  /payment/{id}       — estado del pago (fuente de verdad para verificación;
                             x-api-key; el SDK oficial NO le añade Bearer)
- GET  /min-amount         — importe mínimo del par currency_from→currency_to
- GET  /merchant/coins     — monedas habilitadas del comercio (sondeo read-only)

Endpoints que EXIGEN credenciales del panel y por eso NO se usan (v1.6.8):
- GET  /payment/           — LISTAR pagos (?invoiceId=…): exige x-api-key Y
                             Bearer JWT de POST /auth con email + contraseña
                             de la cuenta (documentación oficial y SDK oficial:
                             «Some NOWPayments endpoints, including
                             GET /v1/payment/ …, require both x-api-key and a
                             Bearer JWT»). La tienda NO almacena ni usa esas
                             credenciales (decisión del titular, modelo
                             BotUlp: solo API Key + IPN Secret).
- POST /auth               — emite ese JWT (email + contraseña): NO se llama.

Verificado contra la API real (v1.2.0, sondas de solo lectura sin clave):
- GET /v1/merchant/coins existe y exige clave (403 INVALID_API_KEY sin ella).
- GET /v1/merchant/crypto-currencies NO existe (404 «Endpoint not found») —
  fue la causa del 404 del botón «Probar credenciales».
- GET /v1/invoice/{id} NO existe (404 en ambos entornos): el estado de una
  factura alojada solo se conoce por IPN (payment_id) o por GET /payment/{id}.

Autenticación (v1.6.8, modelo BotUlp):
- SOLO x-api-key: header permanente del cliente en TODOS los endpoints usados
  (POST /invoice, GET /payment/{id}, GET /merchant/coins, GET /min-amount).
- La detección de pagos de facturas alojadas es POR IPN (firma HMAC-SHA512
  con el IPN Secret): el callback oficial trae payment_id + invoice_id y es
  la ÚNICA vía automática para conocer el payment_id cuando la moneda se
  elige en la página (v. app/services/payments.py: minería de webhook_events,
  conciliación y recuperación manual con payment_id del panel).
- El email y la contraseña del panel NO son credenciales de esta tienda: no
  existen variables de configuración para ellas desde v1.6.8.

Entornos SEPARADOS con claves propias: sandbox https://api-sandbox.nowpayments.io/v1
· producción https://api.nowpayments.io/v1 (una clave de un entorno no existe en
el otro).
"""

from __future__ import annotations

import logging

import httpx

from app.integrations.nowpayments.schemas import (
    NpAuthError,
    NpCurrencies,
    NpError,
    NpInvoice,
    NpMinAmount,
    NpParseError,
    NpPayment,
)

logger = logging.getLogger(__name__)


class NowPaymentsClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.nowpayments.io/v1",
        timeout: float = 30.0,
    ):
        if not api_key:
            raise ValueError("NowPaymentsClient requiere NOWPAYMENTS_API_KEY")
        # v1.6.8 (modelo BotUlp): la ÚNICA credencial de la pasarela es la API
        # key. Sin email/contraseña del panel y sin JWT: ni credenciales ni
        # código que las use (GET /payment/ exige JWT y NO se usa).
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
        return self._parse_response(resp, method, path)

    @staticmethod
    def _parse_response(resp: httpx.Response, method: str, path: str) -> dict:
        if resp.status_code in (401, 403):
            try:
                detail = resp.json()
                message = detail.get("message") if isinstance(detail, dict) else str(detail)
            except Exception:
                message = resp.text[:200]
            raise NpAuthError(
                f"NOWPayments {resp.status_code} en {method} {path}: {message}",
                status_code=resp.status_code,
            )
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
    ) -> NpInvoice:
        """POST /v1/invoice — SOLO campos oficiales (v1.6.1).

        La API real respondía 400 «fixed_rate is not allowed»: ese campo NO
        existe en Create Invoice (la documentación oficial define
        `is_fixed_rate`/`is_fee_paid_by_user`, no aplicados aquí: congelan la
        tasa solo 10 minutos).

        v1.6.8 — el flujo original v1.6.5 se conserva EXACTO: NUNCA se envía
        `pay_currency`. Según la documentación oficial es OPCIONAL («If not
        specified, can be chosen on the invoice_url») y aquí no se especifica:
        el cliente elige LIBREMENTE cualquier criptomoneda en la página
        alojada de NOWPayments. Sin moneda fija, el pago se crea cuando el
        cliente elige la moneda y su payment_id llega por IPN (el listado
        GET /payment/?invoiceId= exige JWT del panel: NO se usa).
        """
        body: dict = {
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "order_id": order_id,
        }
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

    async def get_invoice(self, invoice_id: str) -> NpPayment:  # pragma: no cover
        """ELIMINADO (v1.2.0): GET /v1/invoice/{id} no existe en la API real
        (404 «Endpoint not found» en ambos entornos, verificado 2026-11-30).
        El estado de una factura alojada se conoce por IPN (payment_id) y se
        verifica con GET /payment/{payment_id} (solo x-api-key). El listado
        GET /payment/?invoiceId= exige JWT del panel: NO se usa (v1.6.8)."""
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
