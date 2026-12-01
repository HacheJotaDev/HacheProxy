"""Servicio de pedidos: ciclo comercial completo con seguridad financiera.

Flujo: cotización → pedido (aceptación de términos) → pago verificado →
aprovisionamiento autorizado → entrega → registro contable.

Reglas de seguridad:
- Las transiciones de estado son atómicas (UPDATE ... WHERE status = estado_previo).
  Dos procesos que compiten por el mismo pedido: solo uno gana.
- Nunca se repite una operación financiera de resultado desconocido sin consultar
  antes su estado (Idempotency-Key en el proveedor + revisión manual).
- Si el costo vigente supera el límite de rentabilidad, el pedido pasa a revisión.
- Las operaciones reales requieren live_orders_enabled=true (gate comercial).
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select, update

from app.config import Settings
from app.db.models import Order, Payment, Product, User
from app.integrations.hproxy import (
    HProxyError,
    InsufficientResellerBalance,
    ProductUnavailable,
    ProviderPriceChanged,
    ProviderQuote,
)
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services import audit, ledger
from app.services.catalog import CatalogService
from app.services.crypto import SecretBox
from app.services.notifier import Notifier
from app.services.pricing import PricingService
from app.services.settings_service import SettingsService

logger = get_logger(__name__)


class OrderError(Exception):
    pass


class QuantityError(OrderError):
    pass


class LimitsExceeded(OrderError):
    pass


class CommercialGateError(OrderError):
    """La operación comercial no reúne las condiciones de seguridad.

    v1.1.1 (auditoría comercial): los precios del catálogo simulado NO pueden
    usarse en ventas reales. Si el gate comercial (LIVE_ORDERS_ENABLED) está
    activo con el proveedor o la pasarela en modo simulado, el pedido se
    bloquea: cobrar dinero real por productos demo o aprovisionamiento
    simulado no es aceptable.
    """


class OrderService:
    def __init__(
        self,
        session,
        settings: Settings,
        settings_svc: SettingsService,
        hproxy,
        notifier: Notifier,
        secret_box: SecretBox,
    ):
        self.session = session
        self.settings = settings
        self.svc = settings_svc
        self.hproxy = hproxy
        self.notifier = notifier
        self.box = secret_box
        self.pricing = PricingService(session, settings, settings_svc)
        self.catalog = CatalogService(session, settings)

    # ---------------------------------------------------------------- utilidades

    async def _transition(self, order_id: int, from_status: str, to_status: str) -> bool:
        res = await self.session.execute(
            update(Order)
            .where(Order.id == order_id, Order.status == from_status)
            .values(status=to_status, updated_at=func.now())
        )
        ok = res.rowcount == 1
        if ok:
            await self.session.flush()
        return ok

    @staticmethod
    def _gen_number() -> str:
        return f"HJ-{datetime.now(timezone.utc):%Y%m%d}-{secrets.token_hex(2).upper()}"

    def reseller_customer_id(self, user: User) -> str:
        return self.settings.reseller_customer_id(user.telegram_id)

    # ---------------------------------------------------------------- cotización y creación

    @staticmethod
    def validate_quantity(product: Product, quantity: int) -> None:
        # v1.4.0: allowedQuantities (spec oficial) = el producto SOLO se
        # vende en esos tamaños de pack (p. ej. tiers de Mbps).
        allowed = [int(q) for q in (product.meta or {}).get("allowed_quantities", []) if str(q).isdigit()]
        if allowed and int(quantity) not in allowed:
            raise QuantityError(
                "Este producto solo se vende en estos tamaños: "
                + ", ".join(str(q) for q in sorted(allowed))
                + f" {product.unit}."
            )
        if quantity < product.min_quantity:
            raise QuantityError(
                f"La compra mínima para {product.name or product.provider_product_id} es "
                f"{product.min_quantity} {product.unit}."
            )
        if product.max_quantity is not None and quantity > product.max_quantity:
            raise QuantityError(
                f"La compra máxima permitida es {product.max_quantity} {product.unit}."
            )
        if product.step_quantity and quantity % product.step_quantity != 0:
            raise QuantityError(
                f"La cantidad debe ser múltiplo de {product.step_quantity} {product.unit}."
            )

    async def _assert_commercial_gate(self) -> None:
        """Puerta comercial: sin operaciones reales apoyadas en simulaciones.

        Se aplica en producción (APP_ENV=production). En desarrollo/pruebas el
        entorno usa mocks por diseño (la suite simula el ciclo completo sin
        dinero), pero la puerta sigue avisando en el log para que nadie active
        el gate real apoyado en simulaciones sin darse cuenta.

        - LIVE_ORDERS_ENABLED=true exige proveedor HProxy en modo live con
          clave real: los precios simulados nunca se usan en ventas reales.
        - LIVE_ORDERS_ENABLED=true exige pasarela real (NOWPAYMENTS_API_KEY):
          no se factura de verdad contra facturas simuladas.
        """
        live = await self.svc.get_live_orders_enabled()
        if not live:
            return
        provider_ok = self.settings.hproxy_api_mode == "live" and self.settings.hproxy_api_key
        gateway_ok = bool(self.settings.nowpayments_api_key)
        if provider_ok and gateway_ok:
            return
        problems = []
        if not provider_ok:
            problems.append("proveedor HProxy en modo simulado")
        if not gateway_ok:
            problems.append("pasarela NOWPayments sin clave real")
        message = (
            "Operaciones reales (LIVE_ORDERS_ENABLED) activas con: "
            + ", ".join(problems)
            + ". Los precios y facturas simulados no pueden usarse en ventas reales."
        )
        if not self.settings.is_production:
            logger.warning("Puerta comercial (dev): %s", message)
            return
        raise CommercialGateError(message)

    async def check_limits(self, user_id: int, amount_cents: int) -> None:
        open_orders = (
            await self.session.execute(
                select(func.count(Order.id)).where(
                    Order.user_id == user_id,
                    Order.status.in_(("awaiting_payment", "paid", "provisioning")),
                )
            )
        ).scalar_one()
        if open_orders >= self.settings.max_open_orders_per_user:
            raise LimitsExceeded(
                f"Ya tienes {open_orders} pedidos abiertos. Completa o cancela uno antes de continuar."
            )
        if amount_cents > self.settings.max_order_amount_cents:
            raise LimitsExceeded(
                f"El pedido supera el límite por operación ({fmt_usd(self.settings.max_order_amount_cents)}). "
                "Contacta a soporte para montos mayores."
            )
        day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        spent_today = (
            await self.session.execute(
                select(func.coalesce(func.sum(Order.total_cents), 0)).where(
                    Order.user_id == user_id,
                    Order.created_at >= day_start,
                    Order.status.notin_(("cancelled", "failed")),
                )
            )
        ).scalar_one()
        if int(spent_today) + amount_cents > self.settings.daily_purchase_limit_cents:
            raise LimitsExceeded(
                f"El pedido supera tu límite diario de compras ({fmt_usd(self.settings.daily_purchase_limit_cents)})."
            )

    async def quote_order(
        self,
        product: Product,
        quantity: int,
        *,
        country: str | None = None,
        period_days: int | None = None,
    ) -> tuple:
        """Cotiza con el precio comercial vigente (live si está disponible).

        Devuelve (Quote, ProviderQuote|None). Lanza PricingError/BelowMinProfit
        si el beneficio queda por debajo del mínimo aceptable.

        v1.2.0: en modo live (proveedor real) la cotización del proveedor es
        OBLIGATORIA — sin ella no se vende. Antes se caía al costo sincronizado
        (posiblemente obsoleto o de otro entorno): con el proveedor caído, lo
        seguro es no vender. En modo mock (desarrollo/pruebas) se mantiene el
        costo sincronizado como fuente.
        """
        self.validate_quantity(product, quantity)
        live_quote: ProviderQuote | None = None
        if self.settings.hproxy_api_mode == "live" and self.settings.hproxy_api_key:
            try:
                live_quote = await self.hproxy.quote_price(
                    product.provider_product_id,
                    quantity,
                    country=country,
                    period_days=period_days,
                )
            except HProxyError as exc:
                # NUNCA con X-Reseller-Customer-Id aquí: con la cabecera el
                # proveedor devuelve NUESTRA lista minorista, no el costo
                # acordado del socio (spec oficial: «a price quote for a
                # customer uses YOUR retail price list»).
                raise OrderError(
                    "No se pudo obtener la cotización vigente del proveedor. "
                    "Inténtalo de nuevo en unos minutos."
                ) from exc
            if live_quote is None or live_quote.total_cents is None:
                raise OrderError("El proveedor no devolvió una cotización válida.")
        quote = await self.pricing.quote(
            product, quantity, live_quote=live_quote, country=country, period_days=period_days
        )
        return quote, live_quote

    async def create_order(
        self,
        user: User,
        product: Product,
        quantity: int,
        *,
        country: str | None = None,
        period_days: int | None = None,
        terms_version: str,
    ) -> tuple[Order, object]:
        """Registra el pedido tras la aceptación de condiciones. NO crea el pago aquí."""
        await self._assert_commercial_gate()
        quote, _live = await self.quote_order(product, quantity, country=country, period_days=period_days)
        await self.check_limits(user.id, quote.total_cents)

        order = Order(
            number=self._gen_number(),
            user_id=user.id,
            product_id=product.id,
            provider_product_id=product.provider_product_id,
            quantity=quantity,
            unit_label=product.unit,
            country=country,
            period_days=period_days,
            unit_price_cents=quote.unit_price_cents,
            subtotal_cents=quote.subtotal_cents,
            fee_estimate_cents=quote.fee_estimate_cents,
            total_cents=quote.total_cents,
            cost_quote_cents=quote.cost_total_cents,
            markup_percent=quote.markup_percent,
            status="awaiting_payment",
            terms_version=terms_version,
            accepted_at=datetime.now(timezone.utc),
            idempotency_key=None,  # se fija tras conocer el número
        )
        order.idempotency_key = order.number
        self.session.add(order)
        await session_safe_flush(self.session, order)
        await audit.log(
            self.session, "order.created",
            actor_type="client", actor_id=user.telegram_id, entity_type="order", entity_id=order.id,
            data={
                "number": order.number, "product": product.provider_product_id,
                "quantity": quantity, "total_cents": order.total_cents,
                "cost_quote_cents": order.cost_quote_cents, "markup": str(quote.markup_percent),
            },
        )
        return order, quote

    # ---------------------------------------------------------------- pago verificado

    async def on_payment_verified(self, order_id: int, payment: Payment) -> Order | None:
        """Marca el pedido como pagado SOLO si ganó la transición atómica."""
        order = await self.session.get(Order, order_id)
        if order is None:
            return None
        if not await self._transition(order_id, "awaiting_payment", "paid"):
            # v1.6.6 (BUG-04): reconciliación de un parcial ACEPTADO. Cuando
            # NOWPayments cierra la factura como «finished», el comercio ya
            # tomó la decisión humana en su panel (aceptar el pago parcial):
            # la revisión causada por el parcial pendiente queda RESUELTA y el
            # pedido continúa con la política existente (paid → provisioning,
            # con sus propias paradas de seguridad). Mismo camino que
            # admin_retry_provisioning, pero disparado por información
            # auténtica de la pasarela — nunca se fuerza un estado a mano.
            if payment.payment_status == "finished" and await self._transition(order_id, "review", "paid"):
                order.status = "paid"
                order.review_reason = None
                await audit.log(
                    self.session, "order.reconciled_from_review",
                    actor_type="system", entity_type="order", entity_id=order.id,
                    data={
                        "number": order.number,
                        "reason": "Parcial aceptado en NOWPayments (partially_paid → finished)",
                        "payment_id": payment.payment_id,
                        "invoice_id": payment.invoice_id,
                    },
                )
            else:
                logger.info("Pedido %s ya no estaba en awaiting_payment; no-op idempotente", order.number)
                return None
        else:
            order.status = "paid"

        await ledger.record(
            self.session, "revenue",
            credit_cents=order.total_cents, order_id=order.id, payment_id=payment.id,
            description=f"Ingreso pedido {order.number} ({order.provider_product_id} x{order.quantity})",
        )
        if order.fee_estimate_cents > 0:
            await ledger.record(
                self.session, "fee",
                debit_cents=order.fee_estimate_cents, order_id=order.id, payment_id=payment.id,
                description=f"Comisión estimada pasarela pedido {order.number}",
            )
        await audit.log(
            self.session, "order.paid",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={"number": order.number, "invoice_id": payment.invoice_id, "amount_cents": order.total_cents},
        )
        await self.notifier.admin_alert(
            f"💰 Pedido {order.number} pagado: {order.provider_product_id} x{order.quantity} "
            f"= {fmt_usd(order.total_cents)}"
        )

        # Gate comercial: sin aprobación, el pedido pagado queda en revisión.
        if not await self.svc.get_live_orders_enabled():
            await self._to_review(
                order, "Pago recibido; operaciones reales deshabilitadas (LIVE_ORDERS_ENABLED=false)."
            )
            await self.notifier.admin_alert(
                f"⏸️ Pedido {order.number} en revisión: activación comercial pendiente."
            )
            return order

        await self.run_provisioning(order)
        return order

    # ---------------------------------------------------------------- aprovisionamiento

    async def run_provisioning(self, order: Order) -> None:
        """paid → provisioning → completed | review. Nunca repite a ciegas."""
        user = await self.session.get(User, order.user_id)
        if not await self._transition(order.id, "paid", "provisioning"):
            return
        order.status = "provisioning"

        # 1) Costo vigente vs cotizado (tolerancia configurable; 0 = cualquier subida detiene).
        #    Se consulta SIEMPRE al proveedor (mock o live): así la deriva de precio se
        #    detecta también en desarrollo.
        #    v1.2.0: SIN X-Reseller-Customer-Id. La spec oficial es explícita:
        #    «a price quote for a customer uses YOUR retail price list» — con la
        #    cabecera se devuelve NUESTRO precio minorista, no el costo acordado
        #    del socio. El cargo real a NUESTRO monedero es el costo acordado
        #    (chargeCents de la orden), y contra eso se mide la deriva.
        try:
            live_quote = await self.hproxy.quote_price(
                order.provider_product_id, order.quantity,
                country=order.country, period_days=order.period_days,
            )
        except HProxyError as exc:
            await self._to_review(order, f"No se pudo verificar el costo vigente: {exc}")
            return
        product_row = await self.catalog.get(order.product_id)
        if live_quote is not None:
            cost_now = int(live_quote.total_cents)
        elif product_row is not None:
            cost_now = int(product_row.cost_cents) * order.quantity
        else:
            cost_now = int(order.cost_quote_cents)
        tolerance = self.settings.price_drift_tolerance_percent
        allowed = int(Decimal(order.cost_quote_cents) * (Decimal(1) + tolerance / Decimal(100)))
        if cost_now > allowed:
            await self._to_review(
                order,
                f"Costo vigente {fmt_usd(cost_now)} supera el límite de rentabilidad autorizado "
                f"({fmt_usd(allowed)}; cotizado {fmt_usd(order.cost_quote_cents)}).",
            )
            await self.notifier.admin_alert(
                f"⚠️ Pedido {order.number} detenido por cambio de precio: cotizado "
                f"{fmt_usd(order.cost_quote_cents)}, vigente {fmt_usd(cost_now)}."
            )
            return

        customer_id = self.reseller_customer_id(user)

        # 2) Abonar crédito del cliente final (espejo de lo que nos pagó) — idempotente
        try:
            await self.hproxy.grant_customer_credit(
                order.total_cents, request_id=f"grant-{order.number}",
                reseller_customer_id=customer_id, note=f"HJ order {order.number}",
            )
        except HProxyError as exc:
            await self._to_review(order, f"Fallo abonando crédito del cliente en el proveedor: {exc}")
            return
        await self._record_provider_txn(
            kind="credit_grant", external_ref=f"grant-{order.number}", order=order,
            amount_cents=order.total_cents, user_id=user.id,
            description="Crédito cliente final (espejo del pago recibido)",
        )

        # 3) Crear la orden en el proveedor con Idempotency-Key estable
        try:
            result = await self.hproxy.create_order(
                product_id=order.provider_product_id,
                quantity=order.quantity,
                idempotency_key=order.idempotency_key or order.number,
                reseller_customer_id=customer_id,
                country=order.country,
                period_days=order.period_days,
                expected_amount_cents=order.total_cents,
            )
        except InsufficientResellerBalance:
            await self._to_review(order, "Saldo del proveedor insuficiente (402 reseller_balance_insufficient).")
            await self.notifier.admin_alert(
                f"🚨 Pedido {order.number} detenido: SALDO DEL PROVEEDOR INSUFICIENTE. Recarga el balance."
            )
            return
        except ProviderPriceChanged as exc:
            # 409 price_changed: el costo se movió y NO se cobró nada (spec).
            await self._to_review(order, f"El costo cambió y no se cobró nada: {exc}")
            await self.notifier.admin_alert(
                f"⚠️ Pedido {order.number} detenido por cambio de precio del proveedor "
                "(nada se cobró). Vuelve a cotizar y reintenta."
            )
            return
        except ProductUnavailable as exc:
            await self._to_review(order, f"Producto no disponible en el proveedor: {exc}")
            await self.notifier.admin_alert(
                f"⚠️ Pedido {order.number}: el producto ya no está disponible en el proveedor."
            )
            return
        except HProxyError as exc:
            await self._to_review(
                order, f"Error del proveedor al crear la orden (resultado no confirmado): {exc}"
            )
            await self.notifier.admin_alert(
                f"🚨 Pedido {order.number}: error de proveedor en aprovisionamiento: {exc}"
            )
            return

        order.provider_order_id = result.order_id
        order.provider_status = result.status
        await self.session.flush()
        await audit.log(
            self.session, "order.provisioning_started",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={"provider_order_id": result.order_id, "provider_status": result.status},
        )

        if result.status == "completed":
            await self.finalize_delivery(order, charge_cents=result.total_cents)
        # Si aún no está completed, el conciliador hace polling de GET /orders/{id}.

    async def poll_provider_order(self, order: Order) -> None:
        """Consulta el estado de la orden en el proveedor (sin repetir la compra)."""
        user = await self.session.get(User, order.user_id)
        if not order.provider_order_id:
            return
        try:
            result = await self.hproxy.get_order(
                order.provider_order_id, reseller_customer_id=self.reseller_customer_id(user)
            )
        except HProxyError as exc:
            logger.warning("Poll de orden %s falló: %s", order.number, exc)
            return
        order.provider_status = result.status
        await self.session.flush()
        if result.status == "completed" and await self._transition(order.id, "provisioning", "completed"):
            order.status = "completed"
            await self._complete_side_effects(order, charge_cents=result.total_cents)
        elif result.status in {"failed", "cancelled"}:
            await self._to_review(order, f"Orden del proveedor terminó en estado {result.status}.")
        elif result.status in {"refunded", "review", "underpaid"}:
            # Vocabulario público oficial: reembolsos y revisiones humanas
            # requieren intervención; un pago insuficiente sigue esperando
            # (el cliente puede completarlo) pero se avisa al admin.
            if result.status == "underpaid":
                await self.notifier.admin_alert(
                    f"⚠️ Pedido {order.number}: pago INSUFICIENTE según el proveedor "
                    "(underpaid). Se sigue esperando; revisa el pago."
                )
            else:
                await self._to_review(order, f"Orden del proveedor terminó en estado {result.status}.")

    async def finalize_delivery(self, order: Order, charge_cents: int | None) -> None:
        if not await self._transition(order.id, "provisioning", "completed"):
            return
        order.status = "completed"
        await self._complete_side_effects(order, charge_cents=charge_cents)

    async def _complete_side_effects(self, order: Order, charge_cents: int | None) -> None:
        order.completed_at = datetime.now(timezone.utc)
        user = await self.session.get(User, order.user_id)

        charge = int(charge_cents) if charge_cents is not None else order.cost_quote_cents
        await ledger.record(
            self.session, "cost",
            debit_cents=charge, order_id=order.id,
            description=f"Costo proveedor pedido {order.number}",
        )
        await self._record_provider_txn(
            kind="order_charge", external_ref=f"order-{order.number}", order=order,
            amount_cents=-charge, user_id=user.id if user else None,
            description="Cargo del proveedor al balance de revendedor",
        )

        # Entrega: planes (per-GB) o proxies dedicados, cifrados en reposo
        try:
            if order.country is None and order.period_days is None:
                plans = await self.hproxy.list_plans(self.reseller_customer_id(user))
                plan = next(
                    (p for p in plans if p.order_id == order.provider_order_id), None
                ) or (plans[0] if len(plans) == 1 else None)
                order.result = self.box.seal(
                    {
                        "kind": "plan",
                        "plan_id": plan.plan_id if plan else None,
                        "provider_order_id": order.provider_order_id,
                        "gb_total": order.quantity,
                        "note": "Genera tus líneas de proxy desde «Mis proxies».",
                    }
                )
            else:
                proxies = await self.hproxy.list_proxies(
                    order.provider_order_id or "", self.reseller_customer_id(user)
                )
                order.result = self.box.seal({"kind": "proxies", "proxies": proxies})
        except HProxyError as exc:
            logger.warning("Entrega de %s necesita reintento: %s", order.number, exc)
            order.result = self.box.seal(
                {"kind": "pending_delivery", "provider_order_id": order.provider_order_id}
            )
            await self.notifier.admin_alert(f"📦 Pedido {order.number} completado pero la entrega falló: {exc}")

        if user:
            user.total_orders = (user.total_orders or 0) + 1
            user.total_spent_cents = (user.total_spent_cents or 0) + order.total_cents
        await audit.log(
            self.session, "order.completed",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={"number": order.number, "charge_cents": charge},
        )
        if user:
            await self.notifier.user_message(
                user.telegram_id,
                f"✅ Tu pedido {order.number} está completado. "
                "Revisa «Mis proxies» para usar tus proxies.",
            )
        await self.notifier.admin_alert(f"📦 Pedido {order.number} completado (costo {fmt_usd(charge)}).")

    # ---------------------------------------------------------------- regeneración de líneas

    async def generate_lines(self, order: Order, plan_id: str, country: str, count: int, sticky_minutes: int = 10) -> dict:
        user = await self.session.get(User, order.user_id)
        data = await self.hproxy.generate_lines(
            plan_id, count=count, country=country, sticky_minutes=sticky_minutes,
            reseller_customer_id=self.reseller_customer_id(user),
        )
        lines = data.get("lines") or data.get("proxies") or data.get("data") or []
        if isinstance(lines, dict):
            lines = [lines]
        result = self.box.unseal(order.result) or {}
        history = result.setdefault("generated", [])
        history.append(
            {
                "plan_id": plan_id, "country": country, "count": count,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        # v1.1 (BUG-116): el blob de entrega crecía sin límite con el uso;
        # se conservan solo las últimas 20 generaciones.
        result["generated"] = history[-20:]
        order.result = self.box.seal(result)
        await audit.log(
            self.session, "delivery.lines_generated",
            actor_type="client", actor_id=user.telegram_id if user else None,
            entity_type="order", entity_id=order.id,
            data={"plan_id": plan_id, "country": country, "count": count},
        )
        return {"lines": lines, "raw": data}

    # ---------------------------------------------------------------- revisiones y anulaciones

    async def _to_review(self, order: Order, reason: str) -> None:
        for from_status in ("awaiting_payment", "paid", "provisioning"):
            if await self._transition(order.id, from_status, "review"):
                order.status = "review"
                break
        else:
            if order.status == "review":
                order.review_reason = reason
                await self.session.flush()
                return
        order.review_reason = reason
        await self.session.flush()
        await audit.log(
            self.session, "order.review",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={"number": order.number, "reason": reason},
        )

    async def admin_retry_provisioning(self, order: Order, admin_id: int | None = None) -> bool:
        """Reintenta el aprovisionamiento con la MISMA Idempotency-Key (sin doble cobro)."""
        if not await self._transition(order.id, "review", "paid"):
            return False
        order.status = "paid"
        order.review_reason = None
        await audit.log(
            self.session, "order.admin_retry",
            actor_type="admin", actor_id=admin_id, entity_type="order", entity_id=order.id,
            data={"number": order.number},
        )
        await self.run_provisioning(order)
        return True

    async def admin_cancel_and_revoke(self, order: Order, admin_id: int | None = None, reason: str = "") -> bool:
        """Anula el pedido, revoca el crédito del cliente en el proveedor y registra la devolución.

        Permitido desde review, paid o completed (reembolso posterior a entrega).
        """
        from_status = order.status if order.status in ("review", "paid", "completed") else None
        if not from_status:
            return False
        if not await self._transition(order.id, from_status, "refunded"):
            return False
        order.status = "refunded"
        order.failure_reason = reason or order.failure_reason
        user = await self.session.get(User, order.user_id)
        try:
            await self.hproxy.grant_customer_credit(
                -order.total_cents, request_id=f"revoke-{order.number}",
                reseller_customer_id=self.reseller_customer_id(user),
                note=f"Reembolso pedido {order.number}",
            )
            await self._record_provider_txn(
                kind="credit_revoke", external_ref=f"revoke-{order.number}", order=order,
                amount_cents=-order.total_cents, user_id=user.id if user else None,
                description="Reversión de crédito por reembolso",
            )
        except HProxyError as exc:
            await self.notifier.admin_alert(
                f"⚠️ Reembolso de {order.number}: no se pudo revocar el crédito en el proveedor: {exc}"
            )
        entries = await ledger.entries_for_order(self.session, order.id)
        revenue_entry = next((e for e in reversed(entries) if e.entry_type == "revenue"), None)
        await ledger.record(
            self.session, "refund",
            debit_cents=order.total_cents, order_id=order.id,
            description=f"Devolución pedido {order.number}",
            created_by=f"admin:{admin_id}" if admin_id else "system",
            reversal_of_id=revenue_entry.id if revenue_entry else None,
        )
        if user:
            user.total_spent_cents = max(0, (user.total_spent_cents or 0) - order.total_cents)
            await self.notifier.user_message(
                user.telegram_id,
                f"↩️ Tu pedido {order.number} fue reembolsado. El proceso de devolución del pago "
                "se coordina con soporte.",
            )
        await audit.log(
            self.session, "order.refunded",
            actor_type="admin", actor_id=admin_id, entity_type="order", entity_id=order.id,
            data={"number": order.number, "reason": reason},
        )
        return True

    async def cancel_pending(self, order: Order, reason: str, actor: str = "system") -> bool:
        if not await self._transition(order.id, "awaiting_payment", "cancelled"):
            return False
        order.status = "cancelled"
        order.failure_reason = reason
        await audit.log(
            self.session, "order.cancelled",
            actor_type=actor, entity_type="order", entity_id=order.id,
            data={"number": order.number, "reason": reason},
        )
        return True

    async def cancel_obsolete(self, older_than_hours: int, actor_id: int | None = None) -> list[str]:
        """v1.4.0 (BUG-06): cancela pedidos awaiting_payment obsoletos.

        Registro residual de pruebas anteriores (dashboard: awaiting_payment
        antiguos). Solo se tocan pedidos awaiting_payment SIN pago verificado:
        jamás se marca nada como pagado sin evidencia de la pasarela, ni se
        cancelan pagos válidos, ni se borra movimiento financiero alguno. La
        cancelación queda en auditoría (order.cancelled) con el motivo y el
        administrador responsable.
        """
        stale = await self.stale_awaiting_payment(older_than_hours, limit=200)
        numbers: list[str] = []
        for order in stale:
            if await self.cancel_pending(
                order,
                "Cancelado por administración: pedido obsoleto sin pago verificado.",
                actor="admin" if actor_id else "system",
            ):
                numbers.append(order.number)
        if numbers and actor_id:
            await audit.log(
                self.session, "order.obsolete_cleanup",
                actor_type="admin", actor_id=actor_id, entity_type="catalog",
                data={"cancelled": numbers, "older_than_hours": older_than_hours},
            )
        return numbers

    # ---------------------------------------------------------------- consultas (aislamiento por usuario)

    async def get_for_user(self, user_id: int, order_id: int) -> Order | None:
        res = await self.session.execute(
            select(Order).where(Order.id == order_id, Order.user_id == user_id)
        )
        return res.scalar_one_or_none()

    async def orders_for_user(self, user_id: int, limit: int = 10, status: str | None = None) -> list[Order]:
        q = select(Order).where(Order.user_id == user_id).order_by(Order.id.desc()).limit(limit)
        if status:
            q = q.where(Order.status == status)
        return list((await self.session.execute(q)).scalars())

    async def completed_with_deliveries(self, user_id: int, limit: int = 10) -> list[Order]:
        return await self.orders_for_user(user_id, limit=limit, status="completed")

    async def open_order_by_number(self, user_id: int, number: str) -> Order | None:
        res = await self.session.execute(
            select(Order).where(Order.user_id == user_id, Order.number == number)
        )
        return res.scalar_one_or_none()

    async def by_status(self, status: str, limit: int = 50) -> list[Order]:
        res = await self.session.execute(
            select(Order).where(Order.status == status).order_by(Order.id.desc()).limit(limit)
        )
        return list(res.scalars())

    async def stale_awaiting_payment(self, older_than_hours: int, limit: int = 50) -> list[Order]:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=older_than_hours)
        res = await self.session.execute(
            select(Order)
            .where(Order.status == "awaiting_payment", Order.created_at < cutoff)
            .limit(limit)
        )
        return list(res.scalars())

    async def stuck_provisioning(self, older_than_minutes: int, limit: int = 50) -> list[Order]:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)
        res = await self.session.execute(
            select(Order)
            .where(Order.status == "provisioning", Order.updated_at < cutoff)
            .limit(limit)
        )
        return list(res.scalars())

    # ---------------------------------------------------------------- contabilidad auxiliar

    async def _record_provider_txn(
        self, *, kind: str, external_ref: str, order: Order,
        amount_cents: int, user_id: int | None, description: str,
    ) -> None:
        from app.db.models import ProviderTransaction

        balance = await self.svc.get_provider_balance_cents()
        self.session.add(
            ProviderTransaction(
                provider="hproxy", kind=kind, external_ref=external_ref,
                order_id=order.id, user_id=user_id,
                amount_cents=amount_cents, currency="USD",
                balance_after_cents=balance,
                description=description,
            )
        )
        await self.session.flush()


async def session_safe_flush(session, order: Order) -> None:
    """Flush con reintento por colisión de número de pedido (probabilidad ínfima)."""
    from sqlalchemy.exc import IntegrityError

    try:
        await session.flush()
    except IntegrityError:
        order.number = f"HJ-{datetime.now(timezone.utc):%Y%m%d}-{secrets.token_hex(3).upper()}"
        await session.flush()
