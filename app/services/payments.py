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
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, update

from app.config import Settings
from app.db.models import Order, Payment, WebhookEvent
from app.integrations.nowpayments import NpError, NpPayment, verify_ipn_signature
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


class PaymentService:
    def __init__(
        self,
        session,
        settings: Settings,
        settings_svc: SettingsService,
        np_client,
        notifier: Notifier,
        order_service: OrderService,
    ):
        self.session = session
        self.settings = settings
        self.svc = settings_svc
        self.np = np_client
        self.notifier = notifier
        self.orders = order_service

    # ---------------------------------------------------------------- facturas

    def _environment_label(self) -> str:
        return "sandbox" if self.settings.nowpayments_sandbox else "producción"

    async def verify_gateway_auth(self) -> dict:
        """Validación de credenciales de solo lectura (v1.1.1).

        NO crea facturas, pagos ni pedidos: consulta un endpoint GET
        autenticado (lista de monedas del comercio) y clasifica el
        resultado. La respuesta nunca incluye la clave API: solo el
        entorno configurado, el estado y una pista de corrección.

        Devuelve {"ok": bool, "status": "ok|auth_error|error",
                  "http_status": int|None, "environment": str,
                  "base_url": str, "hint": str}.
        """
        environment = self._environment_label()
        base_url = self.settings.nowpayments_base_url
        result: dict = {
            "ok": False,
            "status": "error",
            "http_status": None,
            "environment": environment,
            "base_url": base_url,
            "hint": "",
        }
        try:
            await self.np.get_merchant_currencies()
        except NpError as exc:
            result["http_status"] = exc.status_code
            if exc.status_code in (401, 403):
                result["status"] = "auth_error"
                result["hint"] = (
                    f"HTTP {exc.status_code}: la clave API no pertenece al entorno "
                    f"«{environment}». NOWPayments emite claves por entorno: genera la "
                    "clave en el mismo panel que el entorno configurado "
                    "(NOWPAYMENTS_SANDBOX) o cambia el entorno."
                )
            else:
                result["status"] = "error"
                result["hint"] = f"La pasarela no respondió correctamente: {exc}"
            return result
        result["ok"] = True
        result["status"] = "ok"
        result["hint"] = f"Autenticación correcta contra el entorno «{environment}»."
        return result

    async def create_invoice_for_order(self, order: Order, pay_currency: str | None = None) -> Payment:
        """Genera la factura NOWPayments para un pedido awaiting_payment."""
        total_cents = int(order.total_cents)
        if pay_currency:
            pay_currency = pay_currency.lower()
            enabled = await self.svc.get_enabled_currencies()
            if enabled and pay_currency not in enabled:
                raise PaymentError("Esa criptomoneda no está habilitada en esta tienda.")
            try:
                min_amount = await self.np.get_min_amount("usd", pay_currency)
            except NpError as exc:
                raise PaymentError(f"No se pudo consultar el importe mínimo: {exc}") from exc
            if total_cents < int(min_amount.min_amount * 100):
                raise MinAmountError(
                    f"El importe mínimo para pagar en {pay_currency.upper()} es "
                    f"${min_amount.min_amount:.2f} y tu pedido es {fmt_usd(total_cents)}. "
                    "Elige otra cripto o aumenta la cantidad."
                )
        try:
            invoice = await self.np.create_invoice(
                price_amount=float(Decimal(total_cents) / 100),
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
            raw_payload={"create_response": invoice.raw},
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
        try:
            if payment.payment_id:
                return await self.np.get_payment(payment.payment_id)
            if payment.invoice_id:
                return await self.np.get_invoice(payment.invoice_id)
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
