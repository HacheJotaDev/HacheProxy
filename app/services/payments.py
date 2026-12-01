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

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.db.models import Order, Payment, WebhookEvent
from app.integrations.nowpayments import NpAuthError, NpError, NpParseError, NpPayment, verify_ipn_signature
from app.logging_setup import get_logger
from app.money import decimal_to_cents, fmt_usd, is_partial
from app.services import audit, ledger
from app.services.notifier import Notifier
from app.services.orders import OrderService
from app.services.settings_service import SettingsService

logger = get_logger(__name__)

PAY_OK_STATUSES = ("finished", "confirmed", "sending")
PAY_BAD_STATUSES = ("failed", "expired")
PAYMENT_REFUND = "refunded"

# v1.6.6 (BUG-04): ciclo de vida OFICIAL de un pago NOWPayments (documentación
# «Payment statuses»): waiting → confirming → confirmed → sending → finished,
# con parcialidad explícita (partially_paid) y terminales negativas
# (failed/expired/refunded). El RANK define la MONOTONÍA: un evento que llega
# tarde (IPN duplicado/reordenado, consulta antigua) NUNCA rebobina un estado
# más avanzado — p. ej. un IPN «waiting» tras «finished» es un no-op.
STATUS_RANK = {
    "waiting": 0,
    "confirming": 1,
    "confirmed": 2,
    "sending": 2,
    "partially_paid": 3,
    "finished": 4,
    "failed": 4,
    "expired": 4,
    "refunded": 5,
}

# v1.6.6 (BUG-06): los pagos en «partially_paid» (decisión del comercio
# pendiente en el panel de NOWPayments) permanecen en la cola de conciliación
# durante esta ventana: si el comercio ACEPTA el parcial (partially_paid →
# finished, la transición real del incidente de producción), el conciliador lo
# detecta y reconcilia el pedido sin intervención manual.
PARTIAL_RECHECK_DAYS = 30


class PaymentError(Exception):
    pass


class PaymentRequestError(PaymentError):
    """v1.6.1: la pasarela rechazó la SOLICITUD (HTTP 4xx: cuerpo inválido,
    p. ej. un campo no admitido). No es una caída: el cliente recibe un
    mensaje distinto de «pasarela no disponible» y el admin la causa exacta.
    """

    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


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
        "alt_http_status", "recommendation", "hint", "mock",
        "jwt_configured" (v1.6.6) }.
        """
        environment = self._environment_label()
        base_url = self.settings.nowpayments_base_url
        alt_environment = "producción" if self.settings.nowpayments_sandbox else "sandbox"
        alt_base_url = (
            "https://api.nowpayments.io/v1" if self.settings.nowpayments_sandbox
            else "https://api-sandbox.nowpayments.io/v1"
        )
        # v1.6.6 (BUG-01): diagnóstico de las credenciales JWT (sin valores).
        # El cliente real expone la property has_jwt_credentials; el mock no
        # la define (simulación: sin JWT real).
        _jwt_attr = getattr(self.np, "has_jwt_credentials", None)
        result: dict = {
            "ok": False, "status": "error", "http_status": None,
            "environment": environment, "base_url": base_url,
            "alt_environment": alt_environment, "alt_base_url": alt_base_url,
            "alt_ok": None, "alt_http_status": None, "recommendation": "",
            "hint": "", "mock": False,
            "jwt_configured": bool(_jwt_attr() if callable(_jwt_attr) else _jwt_attr),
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

    async def create_invoice_for_order(self, order: Order) -> Payment:
        """Genera la FACTURA ALOJADA de NOWPayments para un pedido awaiting_payment.

        v1.6.0 — un solo formato de pago (requisito comercial, compatible con
        la documentación oficial de la API):
        - Factura alojada SIEMPRE (POST /v1/invoice): `pay_currency` e
          `ipn_callback_url` son OPCIONALES y la respuesta trae
          `invoice_url`, el enlace individual de pago («💳 Pagar ahora»).
        - v1.6.7 — SIN email/contraseña del panel: si NOWPAYMENTS_PAY_CURRENCY
          está configurado, la factura se completa con POST /v1/invoice-payment
          (endpoint oficial «Create payment by invoice», SOLO x-api-key) y el
          `payment_id` queda guardado DESDE LA CREACIÓN: el estado se consulta
          con GET /v1/payment/{payment_id} y la conciliación NO necesita JWT.
          La experiencia en Telegram NO cambia (mismo botón «💳 Pagar ahora»
          con la misma página alojada de NOWPayments).
        - Si invoice-payment falla (p. ej. moneda bajo el mínimo) la factura
          SIGUE siendo válida: degradación controlada al modo v1.6.0 (la
          moneda se elige en la página; el pago llega por IPN / respaldo JWT).
        - Sin PUBLIC_BASE_URL no hay IPN: el pago se DESCUBRE por consulta
          (payment_id conocido por la creación, minería de webhook_events o
          listado opcional con JWT) al pulsar «Ya pagué» y en la conciliación.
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

        # v1.6.7: moneda fija OPCIONAL (NOWPAYMENTS_PAY_CURRENCY). Si crear la
        # factura con ella es rechazado por 4xx (p. ej. por debajo del mínimo
        # del par), se reintenta SIN moneda: el cliente vuelve a elegir en la
        # página (modo v1.6.0) y la compra NUNCA se bloquea por la moneda.
        pay_currency_cfg = (self.settings.nowpayments_pay_currency or "").strip().lower() or None
        moneda_fija_valida = pay_currency_cfg is not None
        try:
            invoice = await self.np.create_invoice(
                price_amount=price_amount,
                price_currency="usd",
                order_id=order.number,
                order_description=f"HacheProxy — pedido {order.number}",
                # Opcional según la API: sin dominio público no se envía.
                ipn_callback_url=self.settings.ipn_callback_url or None,
                success_url=self.settings.public_base_url or None,
                cancel_url=self.settings.public_base_url or None,
                # v1.6.1: SOLO campos oficiales de Create Invoice. Nada de
                # «fixed_rate» (400 real «fixed_rate is not allowed»).
                pay_currency=pay_currency_cfg,
            )
        except NpError as exc:
            if pay_currency_cfg and exc.status_code is not None and 400 <= exc.status_code < 500:
                logger.warning(
                    "Factura con pay_currency=%s rechazada (HTTP %s); reintento sin moneda fija: %s",
                    pay_currency_cfg, exc.status_code, exc,
                )
                try:
                    invoice = await self.np.create_invoice(
                        price_amount=price_amount,
                        price_currency="usd",
                        order_id=order.number,
                        order_description=f"HacheProxy — pedido {order.number}",
                        ipn_callback_url=self.settings.ipn_callback_url or None,
                        success_url=self.settings.public_base_url or None,
                        cancel_url=self.settings.public_base_url or None,
                    )
                except NpError as exc2:
                    invoice = None  # type: ignore[assignment]
                    invoice_exc: NpError = exc2
                else:
                    # La moneda fija fue RECHAZADA por la pasarela: la factura
                    # queda en modo compatible y NO se intenta el pago con esa
                    # misma moneda (volvería a rechazarse).
                    moneda_fija_valida = False
                    await audit.log(
                        self.session, "payment.invoice_currency_fallback",
                        actor_type="system", entity_type="order", entity_id=order.id,
                        data={"pay_currency": pay_currency_cfg, "http_status": exc.status_code},
                    )
            else:
                invoice = None  # type: ignore[assignment]
                invoice_exc = exc
        else:
            invoice_exc = None
        if invoice is None:
            exc = invoice_exc
            assert exc is not None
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
            if exc.status_code is not None and 400 <= exc.status_code < 500:
                # v1.6.1: 4xx = SOLICITUD inválida (p. ej. campo no admitido
                # como «fixed_rate is not allowed»), no «pasarela caída».
                raise PaymentRequestError(
                    f"NOWPayments rechazó la solicitud de factura (HTTP {exc.status_code}): {exc}",
                    status_code=exc.status_code,
                ) from exc
            raise PaymentError(f"NOWPayments rechazó la factura: {exc}") from exc

        payment = Payment(
            order_id=order.id,
            user_id=order.user_id,
            provider="nowpayments",
            invoice_id=invoice.invoice_id,
            pay_currency=invoice.pay_currency,
            invoice_url=invoice.invoice_url or f"https://nowpayments.io/payment/?iid={invoice.invoice_id}",
            price_amount_usd_cents=total_cents,
            invoice_status=invoice.status,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=self.settings.payment_expiry_hours),
            raw_payload={"mode": "invoice", "create_response": invoice.raw},
        )
        # v1.6.7: pago creado DESDE LA FACTURA (POST /v1/invoice-payment,
        # solo x-api-key) → payment_id conocido desde la creación. Un fallo
        # aquí NO bloquea la compra: la factura sigue válida (modo v1.6.0) y
        # el pago llegará por IPN, minería de eventos o respaldo JWT.
        if pay_currency_cfg and moneda_fija_valida:
            try:
                np_pay = await self.np.create_payment_from_invoice(
                    invoice_id=invoice.invoice_id,
                    pay_currency=pay_currency_cfg,
                    order_description=f"HacheProxy — pedido {order.number}",
                )
            except NpError as exc:
                logger.warning(
                    "POST /invoice-payment falló para la factura %s (la compra continúa en modo "
                    "factura simple; el pago llegará por IPN): %s",
                    invoice.invoice_id, exc,
                )
                payment.raw_payload = {
                    **(payment.raw_payload or {}),
                    "invoice_payment_error": {
                        "class": self._classify_np_error(exc),
                        "message": str(exc)[:300],
                    },
                }
                await audit.log(
                    self.session, "payment.invoice_payment_failed",
                    actor_type="system", entity_type="order", entity_id=order.id,
                    data={"invoice_id": invoice.invoice_id,
                          "class": self._classify_np_error(exc),
                          "http_status": exc.status_code},
                )
            else:
                payment.payment_id = np_pay.payment_id
                payment.pay_currency = np_pay.pay_currency or pay_currency_cfg
                payment.raw_payload = {
                    **(payment.raw_payload or {}),
                    "mode": "invoice+payment",
                    "invoice_payment": np_pay.raw,
                }
        self.session.add(payment)
        await self.session.flush()
        await audit.log(
            self.session, "payment.invoice_created",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={
                "invoice_id": invoice.invoice_id, "amount_cents": total_cents,
                "pay_currency": payment.pay_currency,
                "payment_id_known": bool(payment.payment_id),
            },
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
        except IntegrityError:
            # v1.6.6 (BUG-05): deduplicación por hash del cuerpo — UNA única
            # causa de conflicto (dedup_key único). Cualquier otro error de
            # integridad se relanza: responder «duplicate» a NOWPayments por
            # un fallo interno ocultaría un problema real.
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
        """Localiza el registro local de la factura (v1.6.6 BUG-02: la relación
        invoice_id ↔ pedido interno es la CLAVE de asociación; el payment_id
        es un dato de continuación, no la clave de búsqueda)."""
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

    # v1.6.6 (BUG-02): precedencia para elegir entre VARIOS pagos de la misma
    # factura (el cliente puede reintentar la página alojada y NOWPayments
    # crea UN pago por selección de moneda). No se elige «el primero» a ciegas:
    # se valida cada candidato (invoice_id + order_id) y se prefiere el estado
    # más decisivo; a igualdad gana el más reciente (la API devuelve desc por
    # created_at).
    _CANDIDATE_RANK = {
        "finished": 5,
        "partially_paid": 4,
        "confirmed": 3,
        "sending": 3,
        "confirming": 2,
        "waiting": 1,
        "failed": 0,
        "expired": 0,
        "refunded": 0,
    }

    @staticmethod
    def _classify_np_error(exc: NpError) -> str:
        """v1.6.6 (BUG-03): clase de fallo de la pasarela para el mensaje al
        cliente y los diagnósticos. auth = credenciales/JWT; rate_limit = 429;
        network = sin respuesta (conexión/timeout); provider = HTTP 4xx/5xx
        del proveedor; parse = respuesta ilegible."""
        if isinstance(exc, NpAuthError):
            return "auth"
        if isinstance(exc, NpParseError):
            return "parse"
        if exc.status_code == 429:
            return "rate_limit"
        if exc.status_code is None:
            return "network"
        return "provider"

    async def _mined_payment_ids(self, invoice_id: str) -> list[dict]:
        """v1.6.7: payment_ids AUTÉNTICOS ya recibidos por IPN para la factura.

        Fuente: webhook_events con firma válida (HMAC oficial). No requiere
        JWT ni llamadas de red: los callbacks IPN traen `payment_id` y
        `payment_status`, así que un webhook entregado — aunque el
        procesamiento no pudiera adjuntarlo al registro local — deja la
        evidencia necesaria para recuperar el pago por consulta
        (GET /v1/payment/{id}). Devuelve [{payment_id, rank, status,
        pay_currency, order_id, event_id}] ordenado por decisividad.
        """
        res = await self.session.execute(
            select(WebhookEvent)
            .where(
                WebhookEvent.source == "nowpayments",
                WebhookEvent.signature_valid == True,  # noqa: E712
            )
            .order_by(WebhookEvent.id.desc())
            .limit(500)
        )
        events = res.scalars().all()
        best: dict[str, dict] = {}
        for ev in events:
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            if str(payload.get("invoice_id") or "") != str(invoice_id):
                continue
            pid = str(payload.get("payment_id") or "")
            if not pid:
                continue
            rank = self._CANDIDATE_RANK.get(str(payload.get("payment_status") or "").lower(), 0)
            cur = best.get(pid)
            if cur is None or rank > cur["rank"]:
                best[pid] = {
                    "payment_id": pid,
                    "rank": rank,
                    "status": payload.get("payment_status"),
                    "pay_currency": payload.get("pay_currency"),
                    "order_id": payload.get("order_id"),
                    "event_id": ev.id,
                }
        return sorted(best.values(), key=lambda d: (-d["rank"], -d["event_id"]))

    async def _discover_invoice_payment(
        self, payment: Payment, order_number: str | None = None,
        *, prefer_continuity: bool = True,
    ) -> tuple[NpPayment | None, str | None]:
        """Localiza el pago de una factura alojada SIN depender del email del panel.

        v1.6.6 (BUG-02): valida cada candidato (invoice_id + order_id del
        pedido interno) y elige por precedencia de estado (finished >
        partially_paid > activos > terminales negativos), a igualdad el más
        reciente; TODOS los candidatos quedan auditados en raw_payload.
        Un fallo de la pasarela (401, 429, red, 5xx…) NUNCA se presenta como
        «sin actividad de pago» — el llamante distingue consulta exitosa
        vacía de error real (BUG-03).

        v1.6.7: el email y la contraseña del panel son OPCIONALES. Precedencia:
        1. Minería de webhook_events (IPN firmados ya recibidos; sin red ni
           JWT): cada callback trae payment_id + estado; se elige el más
           decisivo con la misma precedencia de estados.
        2. Listado oficial GET /payment/?invoiceId=… SOLO si hay credenciales
           JWT configuradas (opcionales). Sin ellas NO se intenta (antes la
           API respondía 401 «Authorization header is empty»): se devuelve la
           clase «no_discovery» para que ni el botón ni el conciliador lo
           cuenten como error de la pasarela.
        La verificación FINANCIERA final siempre es GET /v1/payment/{payment_id}
        con x-api-key.
        """
        if not payment.invoice_id:
            return None, None
        # --- 1) minería de eventos IPN firmados (sin JWT, sin red) ---
        mined = await self._mined_payment_ids(str(payment.invoice_id))
        if mined:
            asociables = [
                m for m in mined
                if not (order_number and m["order_id"] and str(m["order_id"]) != str(order_number))
            ]
            excluded = [
                {"payment_id": m["payment_id"], "reason": "order_id_mismatch"}
                for m in mined
                if m not in asociables
            ]
            payment.raw_payload = {
                **(payment.raw_payload or {}),
                "discovered_payments": [
                    {"payment_id": m["payment_id"], "status": m["status"], "order_id": m["order_id"]}
                    for m in mined
                ],
                **({"excluded_payments": excluded} if excluded else {}),
            }
            if excluded:
                logger.warning(
                    "Factura %s: %d evento(s) IPN descartado(s) por asociación inválida (%s)",
                    payment.invoice_id, len(excluded), ", ".join(e["reason"] for e in excluded),
                )
            if not asociables:
                logger.warning(
                    "Factura %s: eventos IPN presentes pero ninguno asociable al pedido %s "
                    "(order_id no coincide).",
                    payment.invoice_id, order_number or "?",
                )
                return None, None
            best = asociables[0]
            # Continuidad: si ya conocíamos un payment_id y está entre los
            # eventos asociables, manda el conocido (SOLO en el descubrimiento
            # normal; la adopción de hermanos lo desactiva para poder elegir
            # el candidato MÁS DECISIVO aunque sea otro payment_id).
            if prefer_continuity and payment.payment_id:
                for m in asociables:
                    if m["payment_id"] == payment.payment_id:
                        best = m
                        break
            logger.info(
                "Factura %s: payment_id %s recuperado de webhook_events (estado %s).",
                payment.invoice_id, best["payment_id"], best["status"],
            )
            return (
                NpPayment(
                    payment_id=best["payment_id"],
                    invoice_id=str(payment.invoice_id),
                    payment_status=best["status"],
                    status=best["status"],
                    pay_currency=best["pay_currency"],
                    order_id=best["order_id"],
                    raw={"mined_event_id": best["event_id"], "source": "webhook_events"},
                ),
                None,
            )
        # --- 2) listado oficial por invoiceId — SOLO con JWT opcional ---
        if not getattr(self.np, "has_jwt_credentials", True):
            logger.info(
                "Factura %s sin payment_id ni eventos IPN firmados: sin vía de descubrimiento "
                "(credenciales JWT opcionales no configuradas).",
                payment.invoice_id,
            )
            return None, "no_discovery"
        try:
            found = await self.np.list_payments_by_invoice(payment.invoice_id, limit=10)
        except NpError as exc:
            kind = self._classify_np_error(exc)
            logger.warning(
                "Descubrimiento de pago por invoiceId=%s falló (%s): %s",
                payment.invoice_id, kind, exc,
            )
            return None, kind
        candidates: list[NpPayment] = []
        excluded: list[dict] = []
        for row in found:
            if not isinstance(row, NpPayment) or not row.payment_id:
                continue
            # Asociación estricta: solo pagos de ESTA factura y de ESTE pedido.
            if row.invoice_id and str(row.invoice_id) != str(payment.invoice_id):
                excluded.append({"payment_id": row.payment_id, "reason": "other_invoice"})
                continue
            if order_number and row.order_id and str(row.order_id) != str(order_number):
                excluded.append({"payment_id": row.payment_id, "reason": "order_id_mismatch"})
                continue
            candidates.append(row)
        # Auditoría completa del descubrimiento (sin montos sensibles: IDs y estados).
        payment.raw_payload = {
            **(payment.raw_payload or {}),
            "discovered_payments": [
                {
                    "payment_id": c.payment_id,
                    "status": c.effective_status,
                    "order_id": c.order_id,
                }
                for c in candidates
            ],
            **({"excluded_payments": excluded} if excluded else {}),
        }
        if excluded:
            logger.warning(
                "Factura %s: %d transacción(es) descartada(s) por asociación inválida (%s)",
                payment.invoice_id, len(excluded), ", ".join(e["reason"] for e in excluded),
            )
        if not candidates:
            if found:
                # La pasarela devolvió pagos pero NINGUNO pertenece a este
                # pedido/factura: no se adopta ninguno (evita contabilizar
                # pagos ajenos). Se registra y se trata como «sin pago propio».
                logger.warning(
                    "Factura %s: %d transacciones informadas por la pasarela, ninguna "
                    "asociable al pedido %s (order_id/invoice_id no coinciden).",
                    payment.invoice_id, len(found), order_number or "?",
                )
            return None, None
        # Continuidad: si ya conocíamos un payment_id y sigue listado, manda
        # (salvo en la adopción de hermanos, que elige el más decisivo).
        if prefer_continuity and payment.payment_id:
            for c in candidates:
                if c.payment_id == payment.payment_id:
                    return c, None
        def _rank(c: NpPayment) -> int:
            return self._CANDIDATE_RANK.get((c.effective_status or "").lower(), 0)

        best: NpPayment | None = None
        best_rank = -1
        for c in candidates:  # orden oficial: más reciente primero
            r = _rank(c)
            if r > best_rank:
                best, best_rank = c, r
        return best, None

    async def _verify_with_api_strict(self, payment: Payment) -> tuple[NpPayment | None, str | None]:
        """v1.6.6 (BUG-03): verificación GET /payment/{payment_id} con clase de
        error. (pago, None) si la API respondió; (None, clase) si falló."""
        if not payment.payment_id:
            return None, None
        try:
            return await self.np.get_payment(payment.payment_id), None
        except NpError as exc:
            kind = self._classify_np_error(exc)
            logger.warning("Verificación con NOWPayments falló (%s): %s", kind, exc)
            return None, kind

    async def _verify_with_api(self, payment: Payment) -> NpPayment | None:
        """Verificación por consulta: GET /payment/{payment_id} (endpoint real,
        autenticado con x-api-key). Compatibilidad: envoltorio de la versión
        estricta que solo devuelve el pago (o None ante cualquier fallo).

        v1.6.0: el payment_id llega por IPN (con dominio público) o por
        descubrimiento con GET /payment/?invoiceId=… (sin dominio); GET
        /invoice/{id} sigue sin existir en la API real (v1.2.0, 404
        verificado en ambos entornos).
        """
        verified, _kind = await self._verify_with_api_strict(payment)
        return verified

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
        """Aplica un estado verificado a payment + order. Idempotente.

        v1.6.6 (BUG-04): máquina de estados MONÓTONA conforme al ciclo de vida
        oficial. Cambios clave:
        - Guard de orden: un evento que llega tarde (IPN reordenado, consulta
          antigua) NUNCA rebobina un estado más avanzado (waiting tras
          finished es un no-op).
        - «finished» = factura CERRADA por NOWPayments: el comercio aceptó el
          pago (total o parcial). Ya no se re-valida la parcialidad: un parcial
          PENDIENTE es «partially_paid»; un parcial ACEPTADO oficialmente es
          «finished» y se reconcilia con la política existente (auditoría del
          faltante + alerta al admin, sin bloquear la entrega).
        - «partially_paid» sigue pasando a revisión humana (decisión pendiente).
        """
        status = np.effective_status
        expected = int(payment.price_amount_usd_cents)
        received, is_estimate = self.received_usd_cents(np, expected)
        current = (payment.payment_status or "").lower()

        # --- Guard de monotonicidad (BUG-04/BUG-05: eventos fuera de orden) ---
        new_rank = STATUS_RANK.get(status, 0)
        cur_rank = STATUS_RANK.get(current, 0)
        if current and new_rank < cur_rank and status != PAYMENT_REFUND:
            # «refunded» es el único evento legítimo posterior a un final.
            logger.info(
                "Evento tardío %s sobre pago %s (estado actual %s): no-op (no rebobina)",
                status, payment.payment_id or payment.invoice_id, current,
            )
            return {"outcome": "stale_event", "status": current}

        # Campos INFORMATIVOS (montos, visualización, auditoría). El
        # payment_status decisivo lo fija la transición atómica de cada rama
        # (no se pre-asigna: el UPDATE ... WHERE compara el estado EN BASE DE
        # DATOS para decidir quién gana la transición final).
        payment.invoice_status = status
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
                payment.is_final = True
                payment.payment_status = status
            else:
                payment.is_final = True
                payment.payment_status = PAYMENT_REFUND
                await self.session.flush()
            return await self._apply_bad_final(payment, status, received)

        # --- parcial PENDIENTE: decisión del comercio aún no tomada ---
        if status == "partially_paid":
            if not payment.is_final:
                res = await self.session.execute(
                    update(Payment)
                    .where(Payment.id == payment.id, Payment.is_final == False)  # noqa: E712
                    .values(is_final=True, payment_status="partially_paid", updated_at=datetime.now(timezone.utc))
                )
                await self.session.flush()
                payment.is_final = True
                payment.payment_status = "partially_paid"
                if res.rowcount == 1:
                    await self._apply_partial(payment, received or 0, is_estimate)
            else:
                payment.payment_status = "partially_paid"
            await self.session.flush()
            return {"outcome": "partial"}

        # --- finished: factura cerrada — pago ACEPTADO (total o parcial) ---
        if status == "finished":
            # Gana la transición quien actualice una fila NO final O un parcial
            # pendiente (partially_paid → finished, la transición real del
            # incidente: el comercio aceptó el parcial desde el panel).
            res = await self.session.execute(
                update(Payment)
                .where(
                    Payment.id == payment.id,
                    or_(Payment.is_final == False, Payment.payment_status == "partially_paid"),  # noqa: E712
                )
                .values(is_final=True, payment_status="finished", paid_at=datetime.now(timezone.utc),
                        updated_at=datetime.now(timezone.utc))
            )
            await self.session.flush()
            if res.rowcount == 1:
                payment.is_final = True
                payment.payment_status = "finished"
            elif current == "finished":
                # Reaplicación idempotente (conciliador + IPN + botón a la vez).
                payment.is_final = True
                payment.payment_status = "finished"
            else:
                await self.session.flush()
                return {"outcome": "already_final"}
            await self.session.flush()
            if is_partial(expected, received):
                # Parcial ACEPTADO oficialmente (partially_paid → finished):
                # la decisión humana se tomó en el panel de NOWPayments. Se
                # registra el faltante y se concilia (sin revisión eterna).
                await audit.log(
                    self.session, "payment.partial_accepted",
                    actor_type="system", entity_type="payment", entity_id=payment.id,
                    data={
                        "order_id": payment.order_id,
                        "expected_cents": expected,
                        "received_cents": received,
                        "estimated": is_estimate,
                        "note": "Parcial aceptado en NOWPayments (finished)",
                    },
                )
                await self.notifier.admin_alert(
                    f"ℹ️ Pedido del pago {payment.invoice_id or payment.payment_id}: NOWPayments "
                    f"cerró la factura como FINISHED con un importe parcial aceptado "
                    f"({fmt_usd(received or 0)} de {fmt_usd(expected)}). Pedido conciliado."
                )
            await self.orders.on_payment_verified(payment.order_id, payment)
            return {"outcome": "paid", "status": "finished"}

        if status in ("confirmed", "sending"):
            if is_partial(expected, received):
                # Parcialidad bajo un estado NO terminal: anomalía → revisión humana
                if not payment.is_final:
                    res = await self.session.execute(
                        update(Payment)
                        .where(Payment.id == payment.id, Payment.is_final == False)  # noqa: E712
                        .values(is_final=True, payment_status="partially_paid", updated_at=datetime.now(timezone.utc))
                    )
                    await self.session.flush()
                    payment.is_final = True
                    payment.payment_status = "partially_paid"
                    if res.rowcount == 1:
                        await self._apply_partial(payment, received or 0, is_estimate)
                else:
                    payment.payment_status = "partially_paid"
                await self.session.flush()
                return {"outcome": "partial"}
            payment.payment_status = status
            await self.session.flush()
            await self.orders.on_payment_verified(payment.order_id, payment)
            return {"outcome": "paid", "status": status}

        # waiting/confirming: sin cambios financieros
        payment.payment_status = status
        await self.session.flush()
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
                f"ℹ️ El pago del pedido {order.number} quedó en estado «{status}». "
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
            f"⚠️ El pago del pedido {order.number} llegó incompleto "
            f"({fmt_usd(received)} de {fmt_usd(payment.price_amount_usd_cents)}). "
            "Está en revisión; soporte te contactará.",
        )
        return {"outcome": "partial"}

    # ---------------------------------------------------------------- verificación manual y conciliación

    async def check_order_payment(self, order: Order) -> str:
        """Verificación manual (botón «Ya pagué»): consulta la API oficial y aplica.

        v1.6.6 (BUG-02/BUG-03): el resultado DISTINGUE la causa:
        - "sin_payment_id": consulta EXITOSA sin pagos aún (mensaje «todavía
          no consta actividad de pago»: es legítimo).
        - "error_pasarela": NO se pudo consultar (401 sin JWT, 429, red,
          timeout, 5xx, respuesta ilegible, o sin vía de descubrimiento).
          NUNCA se muestra como «no hay actividad»: el cliente ve la
          advertencia de verificación fallida y NO vuelve a pagar.
        - "sin_factura": pedido sin factura.
        - Estados de pago verificados: paid/partial/cancelled/refunded/…

        v1.6.7: si el pago conocido sigue SIN actividad (waiting) y la factura
        puede tener otro pago más decisivo (el cliente reintentó en la página
        y pagó otro intento), se re-ejecuta el descubrimiento (minería de
        eventos IPN + listado opcional con JWT) y se ADOPTA el hermano mejor
        solo si su estado supera al actual (nunca rebobina).
        """
        res = await self.session.execute(select(Payment).where(Payment.order_id == order.id))
        payment = res.scalars().first()
        if payment is None:
            return "sin_factura"
        if not payment.payment_id:
            # v1.6.0/1.6.6/1.6.7: factura alojada sin payment_id conocido: se
            # descubre por minería de webhook_events y, si hay credenciales
            # JWT (OPCIONALES), por el listado oficial GET /payment/?invoiceId.
            discovered, err_kind = await self._discover_invoice_payment(payment, order.number)
            if err_kind is not None:
                return "error_pasarela"
            if discovered is None or not discovered.payment_id:
                return "sin_payment_id"
            payment.payment_id = discovered.payment_id
            if discovered.pay_currency:
                payment.pay_currency = discovered.pay_currency
            await self.session.flush()
        verified, _kind = await self._verify_with_api_strict(payment)
        if verified is None:
            return "error_pasarela"
        outcome = await self.apply_status(payment, verified)
        await self.session.flush()
        # v1.6.7: el pago conocido sigue en curso → ¿hay un hermano mejor?
        if outcome.get("outcome") == "in_progress" and payment.invoice_id:
            adopted = await self._maybe_adopt_better_sibling(payment, order)
            if adopted:
                outcome = adopted
        return str(outcome.get("outcome") or outcome.get("status") or "ok")

    async def _maybe_adopt_better_sibling(self, payment: Payment, order: Order) -> dict | None:
        """v1.6.7: adopta un pago hermano MÁS DECISIVO de la misma factura.

        La página alojada puede generar VARIOS pagos (el cliente reintenta y
        paga otro intento). Si el pago conocido sigue «waiting» y el
        descubrimiento (eventos IPN firmados + listado opcional JWT) reporta
        OTRO payment_id de ESTA factura/ESTE pedido con estado superior, se
        adopta su payment_id y se verifica con GET /v1/payment/{id}. Nunca
        rebobina: solo se adopta si el rank del candidato supera al actual.
        """
        discovered, err_kind = await self._discover_invoice_payment(
            payment, order.number, prefer_continuity=False
        )
        if err_kind is not None or discovered is None or not discovered.payment_id:
            return None
        if discovered.payment_id == payment.payment_id:
            return None
        cand_rank = self._CANDIDATE_RANK.get((discovered.effective_status or "").lower(), 0)
        cur_rank = self._CANDIDATE_RANK.get((payment.payment_status or "").lower(), 0)
        if cand_rank <= cur_rank:
            return None
        previous = payment.payment_id
        payment.payment_id = discovered.payment_id
        if discovered.pay_currency:
            payment.pay_currency = discovered.pay_currency
        payment.raw_payload = {
            **(payment.raw_payload or {}),
            "adopted_sibling": {
                "from_payment_id": previous,
                "to_payment_id": discovered.payment_id,
                "reason": discovered.effective_status,
            },
        }
        await self.session.flush()
        await audit.log(
            self.session, "payment.readopted_sibling",
            actor_type="system", entity_type="payment", entity_id=payment.id,
            data={"order_id": order.id, "from_payment_id": previous,
                  "to_payment_id": discovered.payment_id},
        )
        verified, _kind = await self._verify_with_api_strict(payment)
        if verified is None:
            return None
        return await self.apply_status(payment, verified)

    async def reconcile_pending(self, limit: int = 25) -> dict:
        """Conciliación periódica: re-verifica pagos abiertos contra la API.

        v1.6.6 (BUG-06):
        - AISLAMIENTO: un fallo de la pasarela en UN pago (401/429/red) NO
          interrumpe la conciliación de los demás: cada pago se procesa en su
          propio try y el fallo se cuenta y registra.
        - Los pagos en «partially_paid» permanecen en la cola (ventana de
          PARTIAL_RECHECK_DAYS): si el comercio acepta el parcial en el panel
          de NOWPayments (partially_paid → finished, la transición real del
          incidente de producción), el pedido se reconcilia automáticamente
          sin tocar la base de datos a mano ni exigir un nuevo pago.
        - Diagnóstico por clase de error en el reporte.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
        partial_cutoff = datetime.now(timezone.utc) - timedelta(days=PARTIAL_RECHECK_DAYS)
        res = await self.session.execute(
            select(Payment)
            .where(
                or_(
                    # abiertos recientes: sin estado o en ciclo de vida activo
                    and_(
                        Payment.is_final == False,  # noqa: E712
                        Payment.created_at >= cutoff,
                        Payment.payment_status.is_(None)
                        | Payment.payment_status.in_(("waiting", "confirming", "confirmed", "sending")),
                    ),
                    # parciales pendientes: la aceptación del comercio puede
                    # llegar después (partially_paid → finished)
                    and_(
                        Payment.payment_status == "partially_paid",
                        Payment.created_at >= partial_cutoff,
                    ),
                )
            )
            .limit(limit)
        )
        payments = list(res.scalars())
        stats = {
            "checked": 0, "paid": 0, "failed": 0, "errors": 0, "discovered": 0,
            "partial_rechecked": 0,
        }
        err_kinds: dict[str, int] = {}
        for payment in payments:
            is_partial_recheck = payment.payment_status == "partially_paid"
            try:
                # v1.6.0/1.6.6/1.6.7: facturas alojadas sin payment_id: se
                # descubre por minería de webhook_events y, SOLO si hay
                # credenciales JWT (OPCIONALES), por el listado oficial. Sin
                # ninguna de las dos vías NO es un error: se contabiliza como
                # «sin vía de descubrimiento» y se continúa (el pago llegará
                # por IPN o con la moneda fija en las facturas nuevas).
                if not payment.payment_id and payment.invoice_id:
                    order_number = None
                    order_row = await self.session.get(Order, payment.order_id)
                    if order_row is not None:
                        order_number = order_row.number
                    discovered, kind = await self._discover_invoice_payment(payment, order_number)
                    if kind == "no_discovery":
                        stats["no_discovery"] = stats.get("no_discovery", 0) + 1
                        continue
                    if kind is not None:
                        stats["errors"] += 1
                        err_kinds[kind] = err_kinds.get(kind, 0) + 1
                        continue
                    if discovered is None or not discovered.payment_id:
                        continue
                    payment.payment_id = discovered.payment_id
                    if discovered.pay_currency:
                        payment.pay_currency = discovered.pay_currency
                    await self.session.flush()
                    stats["discovered"] += 1
                stats["checked"] += 1
                if is_partial_recheck:
                    stats["partial_rechecked"] += 1
                verified, kind = await self._verify_with_api_strict(payment)
                if verified is None:
                    stats["errors"] += 1
                    if kind:
                        err_kinds[kind] = err_kinds.get(kind, 0) + 1
                    continue
                outcome = await self.apply_status(payment, verified)
                if outcome.get("outcome") in {"paid"}:
                    stats["paid"] += 1
                if outcome.get("status") in PAY_BAD_STATUSES:
                    stats["failed"] += 1
            except NpError as exc:
                # AISLAMIENTO (BUG-06): el fallo de ESTE pago (autenticación,
                # 429, red…) no aborta la conciliación de los demás.
                kind = self._classify_np_error(exc)
                stats["errors"] += 1
                err_kinds[kind] = err_kinds.get(kind, 0) + 1
                logger.warning(
                    "Conciliación del pago %s falló (%s): %s",
                    payment.payment_id or payment.invoice_id, kind, exc,
                )
                continue
        if err_kinds:
            stats["error_kinds"] = err_kinds
        return stats

    async def expire_stale_orders(self) -> int:
        """Cancela pedidos awaiting_payment vencidos (sin pago verificado)."""
        stale = await self.orders.stale_awaiting_payment(self.settings.payment_expiry_hours)
        cancelled = 0
        for order in stale:
            if await self.orders.cancel_pending(order, "Factura vencida sin pago verificado."):
                cancelled += 1
        return cancelled

    # ---------------------------------------------------------------- recuperación v1.6.7

    async def recover_order_payment(
        self, order: Order, payment_id: str, actor_id: int | None = None
    ) -> dict:
        """v1.6.7: recupera una factura histórica mediante su payment_id auténtico.

        Para pedidos pendientes creados antes de v1.6.7 (p. ej. el incidente
        real): el admin aporta el payment_id desde el panel de NOWPayments y
        el bot lo VERIFICA contra la API (GET /v1/payment/{id}, solo
        x-api-key — sin email ni contraseña) antes de usarlo:
        - Asociación EXIGIDA: el pago debe pertenecer a ESTA factura
          (invoice_id) o a ESTE pedido (order_id == número interno). Sin
          asociación se rechaza: no se contabilizan pagos ajenos.
        - No se crea ninguna factura nueva, no se exige re-pago y NO se
          edita la base de datos a mano: el payment_id se adjunta al registro
          local y el estado se aplica con la máquina v1.6.6 (un «finished»
          tras un parcial aceptado concilia el pedido).
        - Idempotente: si el payment_id ya está adjunto, solo re-verifica.
        """
        pid = (payment_id or "").strip()
        if not pid:
            return {"ok": False, "reason": "payment_id_vacio"}
        res = await self.session.execute(select(Payment).where(Payment.order_id == order.id))
        payment = res.scalars().first()
        if payment is None:
            return {"ok": False, "reason": "sin_factura"}
        # El payment_id no puede pertenecer ya a OTRO registro local.
        res_dup = await self.session.execute(
            select(Payment).where(Payment.payment_id == pid)
        )
        dup = res_dup.scalars().first()
        if dup is not None and dup.id != payment.id:
            return {"ok": False, "reason": "payment_id_de_otro_registro"}
        try:
            np_pay = await self.np.get_payment(pid)
        except NpError as exc:
            await audit.log(
                self.session, "payment.recover_failed",
                actor_type="admin", actor_id=actor_id, entity_type="order", entity_id=order.id,
                data={"payment_id": pid, "class": self._classify_np_error(exc),
                      "http_status": exc.status_code},
            )
            return {"ok": False, "reason": "verificacion_fallida",
                    "class": self._classify_np_error(exc)}
        linked_by_invoice = bool(
            payment.invoice_id and np_pay.invoice_id
            and str(np_pay.invoice_id) == str(payment.invoice_id)
        )
        linked_by_order = bool(
            np_pay.order_id and str(np_pay.order_id) == str(order.number)
        )
        if not (linked_by_invoice or linked_by_order):
            await audit.log(
                self.session, "payment.recover_rejected",
                actor_type="admin", actor_id=actor_id, entity_type="order", entity_id=order.id,
                data={"payment_id": pid,
                      "np_invoice_id": np_pay.invoice_id, "np_order_id": np_pay.order_id,
                      "local_invoice_id": payment.invoice_id, "order_number": order.number},
            )
            return {"ok": False, "reason": "no_asociado",
                    "np_status": np_pay.effective_status}
        already = payment.payment_id == pid
        payment.payment_id = pid
        if np_pay.pay_currency:
            payment.pay_currency = np_pay.pay_currency
        payment.raw_payload = {
            **(payment.raw_payload or {}),
            "recovered_manually": {"payment_id": pid, "by_admin_id": actor_id,
                                   "already_attached": already},
        }
        await self.session.flush()
        await audit.log(
            self.session, "payment.recovered_manual",
            actor_type="admin", actor_id=actor_id, entity_type="payment", entity_id=payment.id,
            data={"order_id": order.id, "payment_id": pid, "already_attached": already},
        )
        outcome = await self.apply_status(payment, np_pay)
        await self.session.flush()
        return {"ok": True, "outcome": outcome.get("outcome"),
                "status": outcome.get("status"), "already_attached": already}


async def get_user_telegram_id(session, user_id: int) -> int | None:
    from app.db.models import User

    user = await session.get(User, user_id)
    return user.telegram_id if user else None
