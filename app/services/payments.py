"""Servicio de pagos NOWPayments: facturas, IPN, verificación y conciliación.

Seguridad financiera:
- La firma IPN (HMAC-SHA512 oficial) es obligatoria para aceptar callbacks.
- Cada webhook se registra en webhook_events con deduplicación por hash del
  cuerpo: callbacks repetidos son no-ops idempotentes.
- El estado y el importe recibido se VERIFICAN contra la API de NOWPayments
  (GET /invoice/{id} o GET /payment/{id}) antes de considerar pagado un pedido.
- Una captura de pantalla o el botón «Ya pagué» NO son confirmaciones de pago.
- Pagos parciales (se recibió menos de lo esperado) pasan a revisión humana.
- Solo el proceso que gana la transición atómica is_final=True registra el
  resultado financiero (idempotencia ante concurrencia webhook/conciliador).
- v1.3.1: sin factura en pre-activación (LIVE_ORDERS_ENABLED=false) ni con
  saldo del proveedor insuficiente o no verificable: no se cobra lo que no
  se puede respaldar.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select, update

from app.config import Settings
from app.db.models import Order, Payment, WebhookEvent
from app.integrations.nowpayments import NpError, NpParseError, NpPayment, verify_ipn_signature
from app.logging_setup import get_logger
from app.money import currency_label, decimal_to_cents, fmt_usd, is_partial
from app.services import audit, ledger
from app.services.notifier import Notifier
from app.services.orders import OrderService
from app.services.settings_service import SettingsService

logger = get_logger(__name__)

PAY_OK_STATUSES = ("finished", "confirmed", "sending")
PAY_BAD_STATUSES = ("failed", "expired")
PAYMENT_REFUND = "refunded"


class PaymentError(Exception):
    pass


class PaymentAuthError(PaymentError):
    """La pasarela rechazó la autenticación (HTTP 401/403).

    Causa habitual (v1.1.1): la clave API se generó en un entorno de
    NOWPayments distinto del que apunta el cliente. Sandbox
    (api-sandbox.nowpayments.io) y producción (api.nowpayments.io) son
    entornos SEPARADOS con credenciales propias: una clave del panel
    comercial NO existe en el sandbox y responde 403 «Invalid api key»,
    aunque la clave sea perfectamente válida en producción (y viceversa).
    El diagnóstico se acompaña del entorno configurado
    (NOWPAYMENTS_SANDBOX) para poder corregirlo sin exponer la clave.
    """

    def __init__(self, message: str, status_code: int | None = None, environment: str = ""):
        self.status_code = status_code
        self.environment = environment
        super().__init__(message)


class MinAmountError(PaymentError):
    pass


class CurrencyRequiredError(PaymentError):
    """Sin PUBLIC_BASE_URL no hay IPN: el pago directo exige moneda explícita.

    v1.2.0: una factura alojada solo revela su payment_id por webhook; sin
    dominio público el pago se hace por dirección directa (POST /payment),
    que sí devuelve payment_id consultable. «Moneda automática» no es posible
    en ese modo y se pide elegir una.
    """


class PaymentsDisabledError(PaymentError):
    """La tienda está en pre-activación: no se aceptan pagos reales.

    v1.3.1: con LIVE_ORDERS_ENABLED=false no se emite ninguna factura. Un
    pago aceptado sin aprovisionamiento posible obligaría a reembolsar a
    mano pedido a pedido: mejor no cobrar.
    """


class ProviderBalanceError(PaymentError):
    """El proveedor no respalda el pedido: saldo insuficiente o no verificable.

    v1.3.1: antes de emitir una factura se consulta el saldo REAL del
    revendedor en HProxy (y se actualiza la caché del panel). Si no cubre el
    costo cotizado del pedido — o no se pudo verificar — no se factura:
    cobrar sin poder aprovisionar solo genera reembolsos.
    """


class PaymentService:
    def __init__(
        self,
        session,
        settings: Settings,
        settings_svc: SettingsService,
        np_client,
        hproxy,
        notifier: Notifier,
        order_service: OrderService,
    ):
        self.session = session
        self.settings = settings
        self.svc = settings_svc
        self.np = np_client
        self.hproxy = hproxy
        self.notifier = notifier
        self.orders = order_service

    # ---------------------------------------------------------------- facturas

    def _environment_label(self) -> str:
        return "sandbox" if self.settings.nowpayments_sandbox else "producción"

    async def verify_gateway_auth(self) -> dict:
        """Validación de credenciales de solo lectura (v1.2.0 definitiva).

        NO crea facturas, pagos ni pedidos: consulta GET /merchant/coins
        (ruta oficial; la anterior /merchant/crypto-currencies responde 404).
        Cuando hay clave real configurada, SONDEA TAMBIÉN EL OTRO ENTORNO con
        la misma clave: si la clave solo funciona en uno, el 403 queda
        diagnosticado con una recomendación concreta, sin exponer la clave.

        Devuelve {"ok", "status": ok|auth_error|error, "http_status",
        "environment", "base_url", "alt_environment", "alt_ok",
        "alt_http_status", "recommendation", "hint", "mock"}.
        """
        environment = self._environment_label()
        base_url = self.settings.nowpayments_base_url
        alt_environment = "producción" if self.settings.nowpayments_sandbox else "sandbox"
        alt_base_url = (
            "https://api.nowpayments.io/v1" if self.settings.nowpayments_sandbox
            else "https://api-sandbox.nowpayments.io/v1"
        )
        result: dict = {
            "ok": False, "status": "error", "http_status": None,
            "environment": environment, "base_url": base_url,
            "alt_environment": alt_environment, "alt_base_url": alt_base_url,
            "alt_ok": None, "alt_http_status": None, "recommendation": "",
            "hint": "", "mock": False,
        }
        try:
            await self.np.get_merchant_currencies()
            configured: dict = {"ok": True, "http_status": 200, "error": ""}
        except NpError as exc:
            configured = {"ok": False, "http_status": exc.status_code, "error": str(exc)[:200]}

        api_key = self.settings.nowpayments_api_key
        from app.integrations.nowpayments import MockNowPaymentsClient
        if isinstance(self.np, MockNowPaymentsClient) or not api_key:
            result["mock"] = isinstance(self.np, MockNowPaymentsClient)
            if configured["ok"]:
                result.update(ok=True, status="ok", http_status=200)
                result["hint"] = (
                    "Pasarela simulada (mock): la clave real no se está usando. "
                    "Configura NOWPAYMENTS_API_KEY para validar el entorno real."
                )
            else:
                result["http_status"] = configured["http_status"]
                result["status"] = "auth_error" if configured["http_status"] in (401, 403) else "error"
                result["hint"] = f"La pasarela rechazó la consulta de solo lectura: {configured['error']}"
            return result

        # Clave REAL: sondeo de solo lectura del otro entorno con la misma clave.
        from app.integrations.nowpayments import NowPaymentsClient
        alt_probe = await NowPaymentsClient.probe_auth(api_key, alt_base_url)
        result["alt_ok"] = alt_probe["ok"]
        result["alt_http_status"] = alt_probe["http_status"]

        if configured["ok"]:
            result.update(ok=True, status="ok", http_status=200)
            result["hint"] = f"Autenticación correcta contra el entorno «{environment}»."
            if alt_probe["ok"]:
                result["recommendation"] = (
                    f"La clave también funciona contra «{alt_environment}». "
                    "Revisa en el panel de NOWPayments para qué entorno la generaste."
                )
            return result

        result["http_status"] = configured["http_status"]
        if configured["http_status"] in (401, 403):
            result["status"] = "auth_error"
            if alt_probe["ok"]:
                # Diagnóstico definitivo del 403: la clave es de OTRO entorno.
                target = "false" if self.settings.nowpayments_sandbox else "true"
                result["recommendation"] = (
                    f"La clave NO funciona contra «{environment}» (HTTP "
                    f"{configured['http_status']}) pero SÍ contra «{alt_environment}»: "
                    f"pertenecerá a ese entorno. Pon NOWPAYMENTS_SANDBOX={target}."
                )
                result["hint"] = result["recommendation"]
            else:
                result["hint"] = (
                    f"HTTP {configured['http_status']}: la clave no funciona ni contra "
                    f"«{environment}» ni contra «{alt_environment}». Genera una clave nueva "
                    "en el panel del entorno que quieras usar."
                )
        else:
            result["status"] = "error"
            result["hint"] = f"La pasarela no respondió correctamente: {configured['error']}"
        return result

    async def merchant_currencies_safe(self) -> list[str]:
        """Monedas habilitadas del comercio según la pasarela (solo lectura).

        GET /merchant/coins (ruta oficial). Se usa para el selector de moneda
        cuando la tienda no tiene lista propia configurada: la pasarela sabe
        qué monedas acepta la cuenta. Ante fallo devuelve lista vacía (el
        flujo de compra no puede adivinar): el diagnóstico exacto — error HTTP,
        timeout o lista realmente vacía — se distingue con diagnose_coins().
        """
        try:
            res = await self.np.get_merchant_currencies()
            return [str(c).lower() for c in res.currencies]
        except NpError as exc:
            logger.warning("No se pudieron consultar las monedas del comercio: %s", exc)
            return []

    async def diagnose_coins(self) -> dict:
        """v1.4.0 (BUG-04): diagnóstico de monedas, distinguiendo causas.

        SOLO LECTURA (GET), sin tocar ajustes de la cuenta NOWPayments (que
        comparte con otras tiendas): contrasta las tres fuentes oficiales:
        - Monedas del comercio (GET /merchant/coins, con clave de la cuenta).
        - Monedas generales de la pasarela (GET /currencies, público): si
          responde, la API está viva aunque el comercio no tenga monedas.
        - Monedas habilitadas en ESTA tienda (ajuste local persistente).

        Devuelve {"merchant": {"status", "count", "sample", "shape", "error"},
        "public": {"status", "count", "sample"}, "store": [...], "conclusion",
        "hint"}. Causas DISTINTAS (v1.4.1):
        - "ok" + count>0 → el comercio tiene monedas legibles.
        - "ok" + count==0 → vacío REAL (habilitar en Coin settings).
        - "parse_error"  → la API respondió pero la FORMA no se entendió:
          NO se informa «0 monedas» (puede haberlas: no se pudieron leer).
        - "http_error"   → rechazo HTTP (401/403 = autenticación/entorno).
        - "network_error" → la API no responde.
        La pista indica qué hacer; el cambio en la cuenta lo hace el titular,
        nunca este bot.
        """
        out: dict = {
            "merchant": {"status": "?", "count": 0, "sample": [], "shape": "", "error": ""},
            "public": {"status": "?", "count": 0, "sample": [], "error": ""},
            "store": [],
            "conclusion": "",
            "hint": "",
        }
        # 1) Monedas del comercio (con clave).
        try:
            res = await self.np.get_merchant_currencies()
            raw = res.raw if isinstance(getattr(res, "raw", None), dict) else {}
            coins = [str(c).lower() for c in res.currencies]
            out["merchant"] = {
                "status": "ok",
                "count": len(coins),
                "sample": coins[:8],
                "shape": ",".join(sorted(raw.keys()))[:80],
                "error": "",
            }
        except NpParseError as exc:
            # v1.4.1: la API RESPONDIÓ (probablemente con monedas) pero no se
            # pudo interpretar la respuesta. count = None: NO se afirma «0
            # monedas» — son ILEGIBLES, no inexistentes.
            out["merchant"] = {
                "status": "parse_error",
                "count": None,
                "sample": [],
                "shape": "",
                "error": str(exc)[:200],
            }
        except NpError as exc:
            out["merchant"] = {
                "status": "http_error" if exc.status_code else "network_error",
                "count": None, "sample": [], "shape": "",
                "error": f"HTTP {exc.status_code}" if exc.status_code else str(exc)[:160],
            }
        # 2) Monedas generales (públicas): ¿está la API viva?
        try:
            public = await self.np.get_currencies()
            out["public"] = {
                "status": "ok",
                "count": len(public.currencies),
                "sample": [c for c in public.currencies[:8]],
                "error": "",
            }
        except NpError as exc:
            out["public"] = {
                "status": "http_error" if exc.status_code else "network_error",
                "count": 0, "sample": [],
                "error": f"HTTP {exc.status_code}" if exc.status_code else str(exc)[:160],
            }
        # 3) Monedas habilitadas en ESTA tienda (ajuste local).
        out["store"] = await self.svc.get_enabled_currencies()
        # 4) Conclusión inequívoca (v1.4.1: el error de interpretación NO se
        # informa como «0 monedas» — son monedas ilegibles, no inexistentes).
        m = out["merchant"]
        if m["status"] == "ok" and m["count"] > 0:
            out["conclusion"] = "ok"
            out["hint"] = "La pasarela reporta monedas del comercio."
        elif m["status"] == "ok" and m["count"] == 0:
            out["conclusion"] = "empty_merchant_coins"
            out["hint"] = (
                "La API responde, pero tu comercio NOWPayments no tiene monedas "
                "habilitadas: actívalas en el panel de NOWPayments (Coin settings "
                "→ Coins) con la cuenta del titular. Este bot no cambia ajustes "
                "de la cuenta (compartida con otras tiendas)."
            )
        elif m["status"] == "parse_error":
            out["conclusion"] = "merchant_coins_parse_error"
            out["hint"] = (
                "La API de NOWPayments respondió, pero la respuesta no se pudo "
                "interpretar (formato desconocido). NO se afirma que el comercio "
                "tenga 0 monedas: no se pudieron leer. Actualiza HacheProxy o "
                "reporta la respuesta cruda (sin claves) para adaptar el parser."
            )
        elif out["public"]["status"] == "ok":
            out["conclusion"] = "merchant_coins_error"
            out["hint"] = (
                "La API general responde, pero GET /merchant/coins falló "
                f"({m['error']}). Revisa la clave API de NOWPayments y su entorno."
            )
        else:
            out["conclusion"] = "api_unreachable"
            out["hint"] = (
                "La API de NOWPayments no responde (error de red o HTTP "
                f"{m['error'] or out['public']['error']}). Revisa conectividad."
            )
        return out

    # Estados cuyo coste ya está comprometido contra el saldo del proveedor:
    # se consumirán al aprovisionarse (paid/processing/review) o se liberarán
    # al expirar/cancelarse (awaiting_payment). v1.4.0.
    RESERVING_STATUSES = ("awaiting_payment", "paid", "processing", "review")

    async def _reserved_by_other_orders(self, order_id: int) -> int:
        """v1.4.0: coste comprometido por otros pedidos abiertos.

        Un saldo de $3 no respalda simultáneamente varios pedidos de $3:
        cada factura emitida compromete su coste hasta consumirse o liberarse.
        Se contabiliza el coste cotizado de los pedidos abiertos que aún no se
        reflejaron en el saldo del proveedor (los completados ya lo hicieron;
        los cancelados/expirados/reembolsados liberan su reserva).
        """
        res = await self.session.execute(
            select(func.coalesce(func.sum(Order.cost_quote_cents), 0)).where(
                Order.id != order_id,
                Order.status.in_(self.RESERVING_STATUSES),
            )
        )
        return int(res.scalar_one())

    async def _assert_provider_balance(self, order: Order) -> None:
        """v1.3.1: el proveedor debe poder respaldar el pedido antes de cobrar.

        Consulta el saldo REAL del revendedor (GET del proveedor; actualiza
        la caché del panel con el valor verificado) y exige saldo disponible
        >= costo cotizado del pedido. v1.4.0: «disponible» = saldo − coste ya
        comprometido por otros pedidos abiertos (reserva): sin ella, varios
        pedidos podían comprometer el mismo saldo a la vez y acabar todos en
        reembolso. Saldo insuficiente o no verificable → sin factura: cobrar
        sin poder aprovisionar solo genera reembolsos. La alerta al admin se
        deduplica con «provider_block_alerted» (el conciliador la rearma
        cuando el saldo se recupera).
        """
        cost = int(order.cost_quote_cents)
        reserved = await self._reserved_by_other_orders(order.id)
        try:
            balance = await self.hproxy.reseller_balance()
        except Exception as exc:
            logger.warning("Saldo del proveedor no verificable al facturar: %s", exc)
            raise ProviderBalanceError(
                "No se pudo verificar la disponibilidad del proveedor; sin factura."
            ) from exc
        await self.svc.set("provider_balance_cents", balance.balance_cents)
        available = int(balance.balance_cents) - reserved
        if available < cost:
            await audit.log(
                self.session, "payment.blocked_provider_balance",
                actor_type="system", entity_type="order", entity_id=order.id,
                data={
                    "number": order.number,
                    "provider_balance_cents": balance.balance_cents,
                    "reserved_cents": reserved,
                    "cost_cents": cost,
                },
            )
            if not await self.svc.get("provider_block_alerted", False):
                await self.svc.set("provider_block_alerted", True)
                await self.notifier.admin_alert(
                    f"⛔ VENTA BLOQUEADA: el saldo del proveedor "
                    f"({fmt_usd(balance.balance_cents)}, reservado {fmt_usd(reserved)}) "
                    f"no cubre el costo de un pedido ({fmt_usd(cost)}). "
                    "Recarga el balance para reactivar la venta."
                )
            logger.warning(
                "Factura bloqueada: saldo del proveedor %s − reservado %s < costo %s (pedido %s)",
                balance.balance_cents, reserved, cost, order.number,
            )
            raise ProviderBalanceError(
                f"Saldo del proveedor insuficiente para respaldar el pedido {order.number}."
            )

    async def create_invoice_for_order(self, order: Order, pay_currency: str | None = None) -> Payment:
        """Genera el pago NOWPayments para un pedido awaiting_payment.

        Dos flujos oficiales (v1.2.0):
        - Con PUBLIC_BASE_URL configurado: factura alojada (POST /invoice) con
          página de pago. El payment_id llega después por IPN, cuando el
          cliente elige moneda, y la verificación es GET /payment/{payment_id}.
        - Sin PUBLIC_BASE_URL (sin dominio público no hay IPN): pago directo
          (POST /payment) con moneda explícita. La respuesta incluye
          payment_id + pay_address y el pago se concilia POR CONSULTA, sin
          webhooks. Sin dominio, una factura alojada jamás revelaría su
          payment_id: GET /invoice/{id} no existe en la API real.
        """
        # v1.3.1: pre-activación → sin pagos reales. Un pago aceptado sin
        # aprovisionamiento posible obligaría a reembolsar a mano.
        if not await self.svc.get_live_orders_enabled():
            raise PaymentsDisabledError(
                "La tienda está en pre-activación: los pagos reales no se aceptan "
                "(LIVE_ORDERS_ENABLED=false)."
            )
        # v1.3.1: sin factura si el proveedor no puede respaldar el pedido.
        await self._assert_provider_balance(order)

        total_cents = int(order.total_cents)
        # v1.4.0 (BUG-05): importe de la factura SIEMPRE con precisión de
        # céntimos: USD → float de 2 decimales exactos vía Decimal.quantize
        # (nunca binarios intermedios del estilo 12.340000000000001).
        price_amount = float((Decimal(total_cents) / Decimal(100)).quantize(Decimal("0.01")))
        if pay_currency:
            pay_currency = pay_currency.lower()
            enabled = await self.svc.get_enabled_currencies()
            if enabled and pay_currency not in enabled:
                raise PaymentError("Esa criptomoneda no está habilitada en esta tienda.")
            try:
                min_amount = await self.np.get_min_amount("usd", pay_currency)
            except NpError as exc:
                raise PaymentError(f"No se pudo consultar el importe mínimo: {exc}") from exc
            # El mínimo de la pasarela se expresa en la moneda de origen del
            # par cotizado (usd): se compara con el importe del pedido en USD.
            # Nunca se mezcla con la CANTIDAD en criptomoneda del pago.
            min_cents = decimal_to_cents(Decimal(str(min_amount.min_amount)))
            if total_cents < min_cents:
                raise MinAmountError(
                    f"El importe mínimo para pagar en {currency_label(pay_currency)} es "
                    f"{fmt_usd(min_cents)} (mínimo de la pasarela) y tu pedido es "
                    f"{fmt_usd(total_cents)}. Elige otra cripto o aumenta la cantidad."
                )

        if not self.settings.public_base_url:
            # ---- pago directo: verificable por consulta, sin webhooks ----
            if not pay_currency:
                raise CurrencyRequiredError(
                    "Sin dominio público configurado, el pago se hace a una dirección "
                    "fija: elige una criptomoneda para continuar."
                )
            try:
                direct = await self.np.create_payment(
                    price_amount=price_amount,
                    price_currency="usd",
                    pay_currency=pay_currency,
                    order_id=order.number,
                    order_description=f"HacheProxy — pedido {order.number}",
                    ipn_callback_url=self.settings.ipn_callback_url,
                    fixed_rate=True,
                )
            except NpError as exc:
                if exc.status_code in (401, 403):
                    raise PaymentAuthError(
                        f"NOWPayments rechazó la autenticación (HTTP {exc.status_code}) "
                        f"al crear el pago directo. Entorno configurado: {self._environment_label()}. "
                        "Comprueba que la clave API pertenezca a este entorno.",
                        status_code=exc.status_code,
                        environment=self._environment_label(),
                    ) from exc
                raise PaymentError(f"NOWPayments rechazó el pago directo: {exc}") from exc
            raw = direct.raw or {}
            payment = Payment(
                order_id=order.id,
                user_id=order.user_id,
                provider="nowpayments",
                payment_id=direct.payment_id,
                pay_currency=pay_currency,
                invoice_url=None,
                price_amount_usd_cents=total_cents,
                invoice_status=direct.payment_status or "waiting",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=self.settings.payment_expiry_hours),
                raw_payload={
                    "mode": "direct",
                    "pay_address": raw.get("pay_address"),
                    "pay_amount": direct.pay_amount,
                    "create_response": raw,
                },
            )
            self.session.add(payment)
            await self.session.flush()
            await audit.log(
                self.session, "payment.direct_created",
                actor_type="system", entity_type="order", entity_id=order.id,
                data={"payment_id": direct.payment_id, "amount_cents": total_cents, "pay_currency": pay_currency},
            )
            return payment

        try:
            invoice = await self.np.create_invoice(
                price_amount=price_amount,
                price_currency="usd",
                order_id=order.number,
                order_description=f"HacheProxy — pedido {order.number}",
                ipn_callback_url=self.settings.ipn_callback_url,
                success_url=self.settings.public_base_url or None,
                cancel_url=self.settings.public_base_url or None,
                pay_currency=pay_currency,
                fixed_rate=True,
            )
        except NpError as exc:
            if exc.status_code in (401, 403):
                # Rechazo de autenticación: casi siempre un desajuste de
                # entorno (clave de producción contra sandbox o viceversa).
                # Se relanza como PaymentAuthError para que la capa de bot
                # pueda diagnosticarlo SIN exponer la clave.
                raise PaymentAuthError(
                    f"NOWPayments rechazó la autenticación (HTTP {exc.status_code}) "
                    f"al crear la factura. Entorno configurado: {self._environment_label()}. "
                    "Comprueba que la clave API pertenezca a este entorno.",
                    status_code=exc.status_code,
                    environment=self._environment_label(),
                ) from exc
            raise PaymentError(f"NOWPayments rechazó la factura: {exc}") from exc

        payment = Payment(
            order_id=order.id,
            user_id=order.user_id,
            provider="nowpayments",
            invoice_id=invoice.invoice_id,
            pay_currency=pay_currency or invoice.pay_currency,
            invoice_url=invoice.invoice_url or f"https://nowpayments.io/payment/?iid={invoice.invoice_id}",
            price_amount_usd_cents=total_cents,
            invoice_status=invoice.status,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=self.settings.payment_expiry_hours),
            raw_payload={"mode": "invoice", "create_response": invoice.raw},
        )
        self.session.add(payment)
        await self.session.flush()
        await audit.log(
            self.session, "payment.invoice_created",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={"invoice_id": invoice.invoice_id, "amount_cents": total_cents, "pay_currency": payment.pay_currency},
        )
        return payment

    # ---------------------------------------------------------------- webhook IPN

    async def handle_ipn(self, raw_body: bytes, signature: str | None) -> dict:
        """Procesa un callback IPN. Devuelve {"status": processed|duplicate|ignored|rejected, ...}."""
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("IPN con cuerpo no válido: %s", exc)
            return {"status": "rejected", "code": 400, "reason": "invalid_json"}

        signature_valid = verify_ipn_signature(payload, signature, self.settings.nowpayments_ipn_secret)
        dedup_key = hashlib.sha256(raw_body).hexdigest()
        event = WebhookEvent(
            source="nowpayments",
            event_type=str(payload.get("payment_status") or payload.get("status") or "ipn"),
            external_id=str(payload.get("invoice_id") or payload.get("payment_id") or "") or None,
            dedup_key=dedup_key,
            signature_valid=signature_valid,
            payload=payload,
        )
        self.session.add(event)
        try:
            await self.session.flush()
        except Exception:
            await self.session.rollback()
            return {"status": "duplicate", "code": 200}

        if not signature_valid:
            event.status = "ignored"
            event.error = "invalid_signature"
            await self.session.flush()
            logger.warning("IPN con firma inválida rechazado (invoice=%s)", payload.get("invoice_id"))
            await self.notifier.admin_alert("🚨 Webhook NOWPayments con firma INVÁLIDA rechazado.")
            return {"status": "rejected", "code": 403, "reason": "invalid_signature"}

        invoice_id = payload.get("invoice_id")
        payment_id = payload.get("payment_id")
        payment = await self._find_payment(invoice_id, payment_id)
        if payment is None:
            event.status = "ignored"
            event.error = "unknown_payment"
            await self.session.flush()
            return {"status": "ignored", "code": 200, "reason": "unknown_payment"}

        # v1.2.0: el IPN trae el payment_id del pago creado cuando el cliente
        # eligió moneda en la página de la factura. GET /invoice/{id} no existe
        # en la API real, así que este id es lo que hace el pago consultable:
        # se asocia al registro ANTES de verificar con GET /payment/{id}.
        if payment_id and not payment.payment_id:
            payment.payment_id = str(payment_id)
            await self.session.flush()

        # Verificación directa con el proveedor: la API es la fuente de verdad.
        verified = await self._verify_with_api(payment)
        if verified is None:
            event.status = "failed"
            event.error = "verify_failed"
            await self.session.flush()
            return {"status": "error", "code": 200, "reason": "verify_failed"}

        outcome = await self.apply_status(payment, verified)
        event.status = "processed"
        event.processed_at = datetime.now(timezone.utc)
        await self.session.flush()
        result = {"status": "processed", "code": 200, "outcome": outcome.get("outcome")}
        if outcome.get("status"):
            result["payment_status"] = outcome["status"]
        return result

    async def _find_payment(self, invoice_id, payment_id) -> Payment | None:
        if invoice_id:
            res = await self.session.execute(
                select(Payment).where(Payment.invoice_id == str(invoice_id))
            )
            row = res.scalar_one_or_none()
            if row:
                return row
        if payment_id:
            res = await self.session.execute(
                select(Payment).where(Payment.payment_id == str(payment_id))
            )
            return res.scalar_one_or_none()
        return None

    async def _verify_with_api(self, payment: Payment) -> NpPayment | None:
        """Verificación por consulta: GET /payment/{payment_id} (endpoint real).

        v1.2.0: GET /invoice/{id} NO existe en la API real (404 verificado en
        ambos entornos), así que una factura alojada sin payment_id aún no se
        puede consultar: el payment_id llega por IPN cuando el cliente elige
        moneda. Los pagos directos (sin dominio) traen payment_id desde su
        creación y se concilian por consulta sin webhooks.
        """
        try:
            if payment.payment_id:
                return await self.np.get_payment(payment.payment_id)
        except NpError as exc:
            logger.warning("Verificación con NOWPayments falló: %s", exc)
            return None
        return None

    # ---------------------------------------------------------------- aplicación de estados

    @staticmethod
    def received_usd_cents(np: NpPayment, expected_cents: int) -> tuple[int | None, bool]:
        """(céntimos recibidos, es_estimación) según los datos devueltos por la API."""
        outcome = np.outcome_amount
        if outcome is not None and (np.outcome_currency or "usd").lower() in {"usd", "$"}:
            return decimal_to_cents(Decimal(str(outcome))), False
        status = np.effective_status
        if status == "finished" and np.price_amount is not None:
            return decimal_to_cents(Decimal(str(np.price_amount))), False
        if np.actually_paid is not None and np.pay_amount and np.price_amount:
            try:
                ratio = Decimal(str(np.actually_paid)) / Decimal(str(np.pay_amount))
                estimate = Decimal(str(np.price_amount)) * ratio
                return decimal_to_cents(estimate), True
            except Exception:  # pragma: no cover
                return None, False
        return None, False

    async def apply_status(self, payment: Payment, np: NpPayment) -> dict:
        """Aplica un estado verificado a payment + order. Idempotente."""
        status = np.effective_status
        expected = int(payment.price_amount_usd_cents)
        received, is_estimate = self.received_usd_cents(np, expected)

        payment.invoice_status = status
        payment.payment_status = status
        if np.actually_paid is not None:
            payment.actually_paid = Decimal(str(np.actually_paid))
        if np.pay_amount is not None:
            payment.pay_amount = Decimal(str(np.pay_amount))
        if received is not None:
            payment.received_usd_cents = received
        payment.raw_payload = {**(payment.raw_payload or {}), "last_verified": np.raw}
        await self.session.flush()

        # Estados finales negativos (refunded se aplica siempre: es un evento legítimo
        # posterior incluso sobre pagos ya finalizados)
        if status in PAY_BAD_STATUSES or status == PAYMENT_REFUND:
            if payment.is_final and status != PAYMENT_REFUND:
                return {"outcome": "already_final"}
            if status != PAYMENT_REFUND:
                res = await self.session.execute(
                    update(Payment)
                    .where(Payment.id == payment.id, Payment.is_final == False)  # noqa: E712
                    .values(is_final=True, payment_status=status, updated_at=datetime.now(timezone.utc))
                )
                await self.session.flush()
                if res.rowcount != 1:
                    return {"outcome": "already_final"}
            else:
                payment.is_final = True
                await self.session.flush()
            return await self._apply_bad_final(payment, status, received)

        # Estados positivos
        if status in PAY_OK_STATUSES:
            if is_partial(expected, received):
                # Pago parcial: se recibió menos de lo esperado → revisión humana
                if not payment.is_final:
                    res = await self.session.execute(
                        update(Payment)
                        .where(Payment.id == payment.id, Payment.is_final == False)  # noqa: E712
                        .values(is_final=True, payment_status="partially_paid", updated_at=datetime.now(timezone.utc))
                    )
                    await self.session.flush()
                    if res.rowcount == 1:
                        await self._apply_partial(payment, received or 0, is_estimate)
                return {"outcome": "partial"}
            if status == "finished":
                # finished = factura cerrada y acreditada por NOWPayments
                res = await self.session.execute(
                    update(Payment)
                    .where(Payment.id == payment.id, Payment.is_final == False)  # noqa: E712
                    .values(is_final=True, payment_status="finished", paid_at=datetime.now(timezone.utc),
                            updated_at=datetime.now(timezone.utc))
                )
                await self.session.flush()
                if res.rowcount != 1 and payment.payment_status == "finished":
                    return {"outcome": "already_final"}
            if status in ("confirmed", "sending", "finished"):
                await self.orders.on_payment_verified(payment.order_id, payment)
                return {"outcome": "paid", "status": status}
            return {"outcome": "ok", "status": status}

        # waiting/confirming: sin cambios financieros
        return {"outcome": "in_progress", "status": status}

    async def _apply_bad_final(self, payment: Payment, status: str, received: int | None) -> dict:
        order = await self.session.get(Order, payment.order_id)
        if order is None:
            return {"outcome": "no_order"}
        if status == PAYMENT_REFUND:
            if order.status == "awaiting_payment":
                await self.orders.cancel_pending(order, "Pago reembolsado por NOWPayments.", actor="system")
            await ledger.record(
                self.session, "refund", debit_cents=int(order.total_cents), order_id=order.id,
                payment_id=payment.id, description=f"Pago reembolsado {order.number}",
            )
            await self.notifier.admin_alert(f"↩️ Pago del pedido {order.number} fue REEMBOLSADO por NOWPayments.")
            return {"outcome": "refunded"}
        if order.status == "awaiting_payment":
            await self.orders.cancel_pending(order, f"Pago {status}.", actor="system")
            await self.notifier.user_message(
                await get_user_telegram_id(self.session, order.user_id),
                f"ℹ️ El pago del pedido <b>{order.number}</b> quedó en estado «{status}». "
                "Puedes generar una nueva factura desde el catálogo.",
            )
        return {"outcome": "cancelled", "status": status}

    async def _apply_partial(self, payment: Payment, received: int, is_estimate: bool) -> dict:
        order = await self.session.get(Order, payment.order_id)
        if order is None:
            return {"outcome": "no_order"}
        await self.orders._to_review(
            order,
            f"Pago parcial: recibido {fmt_usd(received)} de {fmt_usd(payment.price_amount_usd_cents)} "
            f"({'estimado' if is_estimate else 'verificado'}). Requiere decisión de reembolso o aceptación.",
        )
        await ledger.record(
            self.session, "adjustment", credit_cents=received, order_id=order.id, payment_id=payment.id,
            description=f"Pago parcial registrado {order.number} ({received}c de {payment.price_amount_usd_cents}c)",
        )
        await self.notifier.admin_alert(
            f"⚠️ PAGO PARCIAL en pedido {order.number}: recibido {fmt_usd(received)} de "
            f"{fmt_usd(payment.price_amount_usd_cents)}. En revisión."
        )
        await self.notifier.user_message(
            await get_user_telegram_id(self.session, order.user_id),
            f"⚠️ El pago del pedido <b>{order.number}</b> llegó incompleto "
            f"({fmt_usd(received)} de {fmt_usd(payment.price_amount_usd_cents)}). "
            "Está en revisión; soporte te contactará.",
        )
        return {"outcome": "partial"}

    # ---------------------------------------------------------------- verificación manual y conciliación

    async def check_order_payment(self, order: Order) -> str:
        """Verificación manual (botón de estado): consulta la API oficial y aplica."""
        res = await self.session.execute(select(Payment).where(Payment.order_id == order.id))
        payment = res.scalars().first()
        if payment is None:
            return "sin_factura"
        if not payment.payment_id:
            # Factura alojada sin IPN todavía (el cliente aún no eligió moneda)
            # o pago aún sin actividad: nada consultable (GET /invoice/{id} no
            # existe en la API real; el payment_id llega por IPN).
            return "sin_payment_id"
        verified = await self._verify_with_api(payment)
        if verified is None:
            return "error_verificacion"
        outcome = await self.apply_status(payment, verified)
        await self.session.flush()
        return str(outcome.get("outcome") or outcome.get("status") or "ok")

    async def reconcile_pending(self, limit: int = 25) -> dict:
        """Conciliación periódica: re-verifica pagos abiertos contra la API."""
        cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
        res = await self.session.execute(
            select(Payment)
            .where(
                Payment.is_final == False,  # noqa: E712
                Payment.created_at >= cutoff,
                Payment.payment_status.is_(None) | Payment.payment_status.in_(
                    ("waiting", "confirming", "confirmed", "sending")
                ),
            )
            .limit(limit)
        )
        payments = list(res.scalars())
        stats = {"checked": 0, "paid": 0, "failed": 0, "errors": 0}
        for payment in payments:
            stats["checked"] += 1
            verified = await self._verify_with_api(payment)
            if verified is None:
                stats["errors"] += 1
                continue
            outcome = await self.apply_status(payment, verified)
            if outcome.get("outcome") in {"paid"}:
                stats["paid"] += 1
            if outcome.get("status") in PAY_BAD_STATUSES:
                stats["failed"] += 1
        return stats

    async def expire_stale_orders(self) -> int:
        """Cancela pedidos awaiting_payment vencidos (sin pago verificado)."""
        stale = await self.orders.stale_awaiting_payment(self.settings.payment_expiry_hours)
        cancelled = 0
        for order in stale:
            if await self.orders.cancel_pending(order, "Factura vencida sin pago verificado."):
                cancelled += 1
        return cancelled


async def get_user_telegram_id(session, user_id: int) -> int | None:
    from app.db.models import User

    user = await session.get(User, user_id)
    return user.telegram_id if user else None
