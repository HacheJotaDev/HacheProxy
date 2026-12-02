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

import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select, update

from app.config import Settings
from app.db.models import Order, Payment, Product, User
from app.integrations.hproxy import (
    CreditAlreadyApplied,
    CustomerCreditInsufficient,
    HProxyError,
    InsufficientResellerBalance,
    ProductUnavailable,
    ProviderAuthError,
    ProviderOrderResult,
    ProviderPriceChanged,
    ProviderQuote,
    RateLimitedError,
    RevokeExceedsCredit,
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

# v1.6.10 (BUG-03): reasignaciones de precio permitidas por intento de
# aprovisionamiento (reintentos LIMITADOS tras un 409 price_changed).
MAX_PRICE_CORRECTIONS = 2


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
        """paid → provisioning → completed | review. Nunca repite a ciegas.

        v1.6.10 (ciclo comercial oficial HProxy, BUG-01..BUG-07):
        1) COSTE: cotización SIN cabecera → yourCostCents (nuestro balance).
           Puerta de deriva vs el costo cotizado en la venta (sin tocar el
           precio histórico del pedido).
        2) IMPORTE COMERCIAL: cotización CON la cabecera del cliente →
           amountCents (lo que la orden debita del CRÉDITO del cliente a
           nuestros precios de panel). ESE es el `expected_amount_cents`
           oficial de POST /orders — jamás el precio de venta del bot ni el
           coste (el incidente v1.6.9 envió 100c de venta y el total real
           era 50c → 409 price_changed).
        3) CRÉDITO: se abona SOLO EL FALTANTE (amountCents − crédito actual
           leído de GET /customer) con request_id ESTABLE `grant-{number}`:
           idempotente oficialmente (409 already_applied = ya aplicado).
           Así la diferencia venta−comercial jamás genera crédito
           reutilizable no previsto (BUG-04).
        4) ORDEN: POST /orders con Idempotency-Key estable (order.number) y
           expected_amount_cents = amountCents cotizado. price_changed →
           re-cotización autoritativa + revalidación de política + reintento
           LIMITADO solo si el nuevo importe es compatible con lo pagado.
        """
        user = await self.session.get(User, order.user_id)
        if not await self._transition(order.id, "paid", "provisioning"):
            return
        order.status = "provisioning"

        # ── 1) Costo vigente (yourCostCents, SIN cabecera) y política ──
        #    Se consulta SIEMPRE al proveedor (mock o live): la deriva de
        #    precio se detecta también en desarrollo.
        try:
            cost_quote = await self.hproxy.quote_price(
                order.provider_product_id, order.quantity,
                country=order.country, period_days=order.period_days,
            )
        except HProxyError as exc:
            await self._to_review(order, f"No se pudo verificar el costo vigente: {exc}")
            return
        product_row = await self.catalog.get(order.product_id)
        cost_now = int(cost_quote.total_cents)
        tolerance = self.settings.price_drift_tolerance_percent
        allowed = int(Decimal(order.cost_quote_cents) * (Decimal(1) + tolerance / Decimal(100)))
        if cost_now > allowed:
            await self._to_review(
                order,
                f"Costo vigente {fmt_usd(cost_now)} supera el límite de rentabilidad autorizado "
                f"({fmt_usd(allowed)}; cotizado {fmt_usd(order.cost_quote_cents)}).",
            )
            await self.notifier.admin_alert(
                f"⚠️ Pedido {order.number} detenido por cambio de precio de reposición: cotizado "
                f"{fmt_usd(order.cost_quote_cents)}, vigente {fmt_usd(cost_now)}. "
                "El pago del cliente está seguro; revisa el nuevo costo y reintenta."
            )
            return

        # ── 2) Importe comercial autoritativo (amountCents CON cabecera) ──
        amount_quote = await self._order_amount_quote(order, user)
        if amount_quote is None:
            await self._to_review(
                order,
                "No se pudo cotizar el importe comercial (amountCents) con la cabecera del "
                "cliente; no se envía expected_amount_cents sin fuente autoritativa.",
            )
            return
        amount_now = int(amount_quote.order_amount_cents or amount_quote.total_cents)

        # ── Política comercial: compatibilidad importe↔pago + margen ──
        incompatible = await self._commercial_policy_check(order, amount_now, cost_now, product_row)
        if incompatible:
            await self._to_review(order, incompatible)
            await self.notifier.admin_alert(
                f"⚠️ Pedido {order.number} requiere revisión comercial: {incompatible}"
            )
            return

        customer_id = self.reseller_customer_id(user)

        # ── 3) Crédito del cliente: SOLO el faltante, request_id estable ──
        granted = await self._grant_credit_for_order(order, user, customer_id, amount_now)
        if granted is None:
            return  # ya quedó en revisión dentro del helper

        # ── 4) Orden en el proveedor (price_changed limitado, clave estable) ──
        result, cost_charged = await self._create_provider_order(
            order, user, customer_id, amount_now
        )
        if result is None:
            return  # ya quedó en revisión dentro del helper

        order.provider_order_id = result.order_id
        order.provider_status = result.status
        order.provider_amount_cents = int(
            result.amount_cents if result.amount_cents is not None else amount_now
        )
        order.provider_cost_cents = int(cost_charged)
        await self.session.flush()
        await audit.log(
            self.session, "order.provisioning_started",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={
                "provider_order_id": result.order_id, "provider_status": result.status,
                "provider_amount_cents": order.provider_amount_cents,
                "provider_cost_cents": order.provider_cost_cents,
                "idempotency_key": order.idempotency_key,
            },
        )

        if result.status == "completed":
            await self.finalize_delivery(order, cost_cents=order.provider_cost_cents)
        # Si aún no está completed, el conciliador hace polling de GET /orders/{id}.

    async def _order_amount_quote(self, order: Order, user: User) -> ProviderQuote | None:
        """Cotización CON la cabecera del cliente: fuente del amountCents.

        La orden corre COMO el cliente (X-Reseller-Customer-Id) y debita SU
        crédito a nuestros precios de panel: el expected_amount_cents oficial
        es el amountCents de ESTA cotización. Nunca el coste ni el precio de
        venta propio del bot (BUG-01).
        """
        try:
            return await self.hproxy.quote_price(
                order.provider_product_id, order.quantity,
                country=order.country, period_days=order.period_days,
                reseller_customer_id=self.reseller_customer_id(user),
            )
        except HProxyError as exc:
            logger.warning("Cotización de importe falló para %s: %s", order.number, exc)
            return None

    async def _commercial_policy_check(
        self, order: Order, amount_now: int, cost_now: int, product_row: Product | None
    ) -> str | None:
        """Revalida la política comercial ante el importe/coste vigentes.

        Devuelve None si todo cumple, o el motivo de revisión:
        - El importe comercial NO puede superar lo que el cliente ya pagó:
          no se le exige otro pago ni se le abona crédito que no pagó.
        - Margen: profit = venta − coste; con precio directo del dueño se
          revisa solo si el coste supera la venta (venta bajo coste);
          sin override aplica el mínimo de beneficio configurado.
        """
        if amount_now > order.total_cents:
            return (
                f"Importe comercial vigente {fmt_usd(amount_now)} SUPERIOR a lo pagado por el "
                f"cliente ({fmt_usd(order.total_cents)}). No se exige otro pago ni se abona "
                "crédito no pagado: revisión humana obligatoria."
            )
        profit_now = order.total_cents - cost_now
        has_direct_price = bool(product_row is not None and product_row.price_override_cents is not None)
        if has_direct_price:
            if profit_now < 0:
                return (
                    f"Coste vigente {fmt_usd(cost_now)} SUPERIOR al precio de venta "
                    f"{fmt_usd(order.total_cents)} (venta bajo coste). Revisión humana."
                )
            return None
        min_profit = await self.svc.get_min_profit_cents()
        if profit_now < min_profit:
            return (
                f"Beneficio vigente {fmt_usd(profit_now)} por debajo del mínimo "
                f"{fmt_usd(min_profit)} (coste {fmt_usd(cost_now)}, venta "
                f"{fmt_usd(order.total_cents)}). Revisión de la política comercial."
            )
        return None

    async def _grant_credit_for_order(
        self, order: Order, user: User, customer_id: str, amount_needed: int,
        *, request_suffix: str = "",
    ) -> bool:
        """Abona al cliente final SOLO el faltante para esta orden (BUG-04).

        - Lee GET /customer (creditCents, mecanismo documentado). Un saldo
          coincidente NO prueba un movimiento aplicado: la prueba del
          movimiento es el request_id — pero para CALCULAR el faltante la
          lectura documentada es la fuente correcta.
        - request_id ESTABLE `grant-{number}` (con sufijo versionado en las
          correcciones de price_changed: cada movimiento es una intención
          distinta; JAMÁS se reutiliza con otro importe un request_id ya
          aplicado ni se genera uno nuevo para REPETIR el mismo intento).
        - already_applied (409 oficial) se reconoce AQUÍ TAMBIÉN además de en
          el cliente: si el movimiento de esta intención ya se aplicó
          (respuesta perdida, reinicio, reintento), continúa como éxito.
        - El residual histórico (p. ej. el grant de 100c del incidente
          v1.6.9) NO se revoca automáticamente: queda documentado y visible.
        """
        credit_before: int | None = None
        try:
            customer = await self.hproxy.get_customer(customer_id)
            credit_before = customer.credit_cents
        except HProxyError as exc:
            # La lectura es diagnóstico, no una puerta: el grant es
            # idempotente por request_id, así que continuar es seguro.
            logger.warning(
                "GET /customer falló para %s (%s): se abona el faltante completo", order.number, exc
            )
        if credit_before is not None and credit_before >= amount_needed:
            await audit.log(
                self.session, "provider.credit_skipped_residual",
                actor_type="system", entity_type="order", entity_id=order.id,
                data={
                    "number": order.number, "customer": customer_id,
                    "credit_before": int(credit_before), "amount_needed": int(amount_needed),
                    "note": "Crédito previo (respaldado por pagos reales) cubre el importe comercial",
                },
            )
            return True
        grant_amount = amount_needed if credit_before is None else max(0, amount_needed - int(credit_before))
        if grant_amount <= 0:
            return True
        request_id = f"grant-{order.number}{request_suffix}"
        already = False
        try:
            result = await self.hproxy.grant_customer_credit(
                grant_amount, request_id=request_id,
                reseller_customer_id=customer_id,
                note=f"HJ order {order.number}",
            )
            already = bool(isinstance(result, dict) and result.get("already_applied"))
        except CreditAlreadyApplied:
            # Defensa en profundidad (el cliente real ya lo convierte): si el
            # request_id de ESTA intención ya está aplicado, es éxito
            # idempotente — nunca un fallo y nunca un request_id nuevo.
            already = True
        except ProviderAuthError as exc:
            await self._to_review(
                order, f"Crédito del cliente NO abonado (clave/cuenta del proveedor): {exc}"
            )
            await self.notifier.admin_alert(
                f"🚨 Pedido {order.number}: problema de AUTENTICACIÓN de aprovisionamiento al abonar crédito: {exc}"
            )
            return None
        except RateLimitedError as exc:
            await self._to_review(
                order, f"Proveedor limitado por tasa (429, Retry-After={exc.retry_after}) al abonar crédito: {exc}"
            )
            return None
        except HProxyError as exc:
            await self._to_review(order, f"Fallo abonando crédito del cliente en la cuenta de aprovisionamiento: {exc}")
            return None
        await self._record_provider_txn(
            kind="credit_grant", external_ref=request_id, order=order,
            amount_cents=grant_amount, user_id=user.id,
            description=(
                "Crédito cliente final (faltante del importe comercial)"
                + (" — YA APLICADO (señal idempotente oficial)" if already else "")
            ),
            payload={
                "request_id": request_id,
                "already_applied": already,
                "amount_needed_cents": int(amount_needed),
                "credit_before_cents": credit_before,
            },
        )
        return True

    async def _create_provider_order(
        self, order: Order, user: User, customer_id: str, amount_now: int
    ) -> tuple[ProviderOrderResult | None, int]:
        """POST /orders con clave estable, expected correcto y reintentos LIMITADOS.

        Devuelve (resultado, coste_cobrado). result=None ⇒ el pedido quedó en
        revisión (motivo ya persistido). Contratos aplicados:
        - Idempotency-Key estable por intención comercial (order.number); un
          reintento CON la misma clave converge a la misma orden (nunca
          doble compra). Nueva clave SOLO tras un 409 duplicate (rechazo
          CIERTO por cuerpo distinto) y como último recurso, persistida.
        - price_changed (409): nada cobrado, nada creado. Re-cotización
          autoritativa + revalidación de política; reintento solo si el
          nuevo importe es compatible con lo ya pagado (máx.
          MAX_PRICE_CORRECTIONS). Sin extraer importes del texto del error:
          el cuerpo oficial trae amountCents.
        - Resultado incierto (timeout/red/5xx): UN reintento inmediato con
          la MISMA clave (converge); si vuelve a fallar → revisión con
          diagnóstico, sin repetir a ciegas.
        """
        key = order.idempotency_key or order.number
        expected = int(amount_now)
        corrections = 0
        key_rederived = False
        network_retry_done = False
        cost_charged = int(order.cost_quote_cents)

        while True:
            try:
                result = await self.hproxy.create_order(
                    product_id=order.provider_product_id,
                    quantity=order.quantity,
                    idempotency_key=key,
                    reseller_customer_id=customer_id,
                    country=order.country,
                    period_days=order.period_days,
                    expected_amount_cents=expected,
                )
                return result, cost_charged
            except ProviderPriceChanged as exc:
                # 409 price_changed OFICIAL: nada cobrado, no hay orden.
                corrections += 1
                if corrections > MAX_PRICE_CORRECTIONS:
                    await self._to_review(
                        order,
                        f"409 price_changed persistente tras {MAX_PRICE_CORRECTIONS} correcciones "
                        f"(nuevo amountCents={exc.new_amount_cents}): revisión humana.",
                    )
                    return None, cost_charged
                amount_quote = await self._order_amount_quote(order, user)
                new_amount = (
                    int(amount_quote.order_amount_cents)
                    if amount_quote is not None and amount_quote.order_amount_cents is not None
                    else exc.new_amount_cents
                )
                if new_amount is None:
                    await self._to_review(
                        order,
                        f"409 price_changed sin amountCents interpretable en el cuerpo "
                        f"({exc.body}): no se extraen importes de textos.",
                    )
                    return None, cost_charged
                cost_now = int(amount_quote.total_cents) if amount_quote is not None else None
                if cost_now is None:
                    try:
                        cost_now = int((await self.hproxy.quote_price(
                            order.provider_product_id, order.quantity,
                            country=order.country, period_days=order.period_days,
                        )).total_cents)
                    except HProxyError as qexc:
                        await self._to_review(
                            order, f"No se pudo re-cotizar el coste tras price_changed: {qexc}"
                        )
                        return None, cost_charged
                product_row = await self.catalog.get(order.product_id)
                incompatible = await self._commercial_policy_check(order, int(new_amount), cost_now, product_row)
                if incompatible:
                    await self._to_review(
                        order,
                        f"price_changed a {fmt_usd(int(new_amount))}: {incompatible}",
                    )
                    await self.notifier.admin_alert(
                        f"⚠️ Pedido {order.number}: el importe de reposición cambió a "
                        f"{fmt_usd(int(new_amount))} (pagado {fmt_usd(order.total_cents)}). "
                        "Nada se cobró; el pago del cliente está seguro."
                    )
                    return None, cost_charged
                expected = int(new_amount)
                order.provider_amount_cents = expected
                await self.session.flush()
                await audit.log(
                    self.session, "order.price_changed_corrected",
                    actor_type="system", entity_type="order", entity_id=order.id,
                    data={"number": order.number, "new_amount_cents": expected, "attempt": corrections},
                )
                if expected > amount_now:
                    # El importe SUBIÓ tras el primer abono: completar el
                    # faltante con un movimiento NUEVO y versionado (cada
                    # movimiento es una intención distinta; el request_id
                    # original ya está ligado a su importe). Si el faltante no
                    # se puede abonar, el helper deja el pedido en revisión.
                    granted_ok = await self._grant_credit_for_order(
                        order, user, customer_id, expected,
                        request_suffix=f"-p{corrections}",
                    )
                    if not granted_ok:
                        return None, cost_charged
                # misma clave (convergencia oficial) — el cuerpo corregido
                continue
            except HProxyError as exc:
                if exc.code == "duplicate" and not key_rederived:
                    # Rechazo CIERTO (la clave quedó ligada a otro cuerpo):
                    # derivar UNA clave versionada, persistida y auditada.
                    key_rederived = True
                    key = f"{order.number}-p2"
                    order.idempotency_key = key
                    await self.session.flush()
                    await audit.log(
                        self.session, "order.idempotency_key_derived",
                        actor_type="system", entity_type="order", entity_id=order.id,
                        data={"number": order.number, "new_key": key, "reason": "409 duplicate"},
                    )
                    continue
                uncertain = exc.status_code is None or exc.status_code >= 500
                if uncertain and not network_retry_done:
                    # Resultado desconocido: UN reintento inmediato con la
                    # MISMA clave converge a la orden ya creada (contrato
                    # oficial); nunca una clave nueva con resultado incierto.
                    network_retry_done = True
                    await asyncio.sleep(2)
                    continue
                if isinstance(exc, CustomerCreditInsufficient):
                    diag = await self._customer_credit_diagnostic(order, customer_id, expected)
                    await self._to_review(order, f"402 customer_credit_insufficient. {diag}")
                    await self.notifier.admin_alert(
                        f"⚠️ Pedido {order.number}: crédito operativo insuficiente "
                        "en la cuenta de aprovisionamiento. "
                        "El pago original está verificado; NO se le pide otro pago. "
                        f"{diag}"
                    )
                    return None, cost_charged
                if isinstance(exc, InsufficientResellerBalance):
                    await self._to_review(
                        order, "Capacidad operativa insuficiente (402)."
                    )
                    await self.notifier.admin_alert(
                        f"🚨 Pedido {order.number} detenido: stock operativo insuficiente. "
                        "Repone el stock operativo en el panel de aprovisionamiento."
                    )
                    return None, cost_charged
                if isinstance(exc, ProductUnavailable):
                    await self._to_review(order, f"Producto sin stock disponible: {exc}")
                    await self.notifier.admin_alert(
                        f"⚠️ Pedido {order.number}: producto sin stock disponible."
                    )
                    return None, cost_charged
                if isinstance(exc, ProviderAuthError):
                    await self._to_review(
                        order, f"Credenciales de aprovisionamiento ({exc.code or exc.status_code}): {exc}"
                    )
                    await self.notifier.admin_alert(
                        f"🚨 Pedido {order.number}: problema de credenciales de aprovisionamiento: {exc}"
                    )
                    return None, cost_charged
                await self._to_review(
                    order,
                    f"Error de aprovisionamiento al crear la orden (resultado no confirmado; "
                    f"reintento SOLO con la misma Idempotency-Key {key}): {exc}",
                )
                await self.notifier.admin_alert(
                    f"🚨 Pedido {order.number}: error de aprovisionamiento: {exc}"
                )
                return None, cost_charged

    async def _customer_credit_diagnostic(self, order: Order, customer_id: str, amount_needed: int) -> str:
        """Diagnóstico del crédito del cliente (GET /customer, documentado)."""
        try:
            customer = await self.hproxy.get_customer(customer_id)
            credit = customer.credit_cents
        except HProxyError as exc:
            return f"No se pudo leer el crédito del cliente ({customer_id}): {exc}"
        if credit is None:
            return f"Crédito del cliente {customer_id} no informado por la cuenta de aprovisionamiento."
        shortfall = max(0, amount_needed - int(credit))
        return (
            f"Cliente {customer_id}: crédito {fmt_usd(int(credit))}, importe necesario "
            f"{fmt_usd(amount_needed)}, faltante {fmt_usd(shortfall)}. "
            "Continúa desde la etapa pendiente con el abono idempotente (sin nuevo pago)."
        )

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
            # v1.6.10 (BUG-04): el asiento de coste usa el yourCostCents
            # verificado al aprovisionar (provider_cost_cents), NO el
            # amountCents de la orden (que es el débito al CRÉDITO del
            # cliente a precios de panel — cifras distintas por diseño).
            cost = order.provider_cost_cents if order.provider_cost_cents is not None else result.total_cents
            await self._complete_side_effects(order, cost_cents=int(cost) if cost is not None else None)
        elif result.status in {"failed", "cancelled"}:
            await self._to_review(order, f"Orden del proveedor terminó en estado {result.status}.")
        elif result.status in {"refunded", "review", "underpaid"}:
            # Vocabulario público oficial: reembolsos y revisiones humanas
            # requieren intervención; un pago insuficiente sigue esperando
            # (el cliente puede completarlo) pero se avisa al admin.
            if result.status == "underpaid":
                await self.notifier.admin_alert(
                    f"⚠️ Pedido {order.number}: pago INSUFICIENTE para cubrir la reposición "
                    "(underpaid). Se sigue esperando; revisa el pago."
                )
            else:
                await self._to_review(order, f"Orden del proveedor terminó en estado {result.status}.")

    async def finalize_delivery(self, order: Order, cost_cents: int | None) -> None:
        if not await self._transition(order.id, "provisioning", "completed"):
            return
        order.status = "completed"
        await self._complete_side_effects(order, cost_cents=cost_cents)

    async def _complete_side_effects(self, order: Order, cost_cents: int | None) -> None:
        order.completed_at = datetime.now(timezone.utc)
        user = await self.session.get(User, order.user_id)

        # v1.6.10 (BUG-04): coste = yourCostCents (débito a NUESTRO balance).
        # Fallback histórico: cost_quote_cents cotizado en la venta. El
        # amountCents comercial queda registrado aparte en provider_amount_cents.
        cost = int(cost_cents) if cost_cents is not None else int(order.cost_quote_cents)
        await ledger.record(
            self.session, "cost",
            debit_cents=cost, order_id=order.id,
            description=f"Costo proveedor pedido {order.number} (yourCostCents)",
        )
        await self._record_provider_txn(
            kind="order_charge", external_ref=f"order-{order.number}", order=order,
            amount_cents=-cost, user_id=user.id if user else None,
            description="Cargo del proveedor al balance de revendedor (yourCostCents)",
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
            await self.notifier.admin_alert(f"🛡 Pedido {order.number} completado pero la entrega falló: {exc}")

        if user:
            user.total_orders = (user.total_orders or 0) + 1
            user.total_spent_cents = (user.total_spent_cents or 0) + order.total_cents
        await audit.log(
            self.session, "order.completed",
            actor_type="system", entity_type="order", entity_id=order.id,
            data={
                "number": order.number,
                "cost_cents": cost,
                "provider_amount_cents": order.provider_amount_cents,
            },
        )
        if user:
            await self.notifier.user_message(
                user.telegram_id,
                f"✅ Tu pedido {order.number} está completado. "
                "Revisa «Mis proxies» para usar tus proxies.",
            )
        await self.notifier.admin_alert(f"🛡 Pedido {order.number} completado (costo {fmt_usd(cost)}).")

    # ---------------------------------------------------------------- regeneración de líneas

    async def generate_lines(
        self,
        order: Order,
        plan_id: str,
        country: str | None,
        count: int,
        sticky_minutes: int | None = None,
    ) -> dict:
        """Genera líneas de proxy desde el plan del pedido.

        v1.6.11 (contrato oficial de generación): `country=None` = rotación
        global (el campo se omite en el cuerpo) y `sticky_minutes=None` =
        línea ROTATIVA (la IP cambia en cada petición; `stickyMinutes` se
        omite). Antes se enviaba siempre `stickyMinutes=10`: ninguna línea
        «rotativa» rotaba de verdad.
        """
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
                "sticky": bool(sticky_minutes),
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
            data={"plan_id": plan_id, "country": country, "count": count,
                  "sticky": bool(sticky_minutes)},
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
        v1.6.10 (BUG-02/BUG-04): la reversión usa el importe REALMENTE abonado
        (sumatorio de los provider_txn credit_grant del pedido — bajo la
        política del faltante NO coincide con el precio de venta) y el
        método oficial direction=revoke con request_id estable
        `revoke-{number}` (idempotente). revoke_exceeds_credit se propaga
        tipado: el admin recibe la cifra restante que nombra el proveedor.
        Nunca se generan request_id nuevos para el mismo intento.
        """
        from_status = order.status if order.status in ("review", "paid", "completed") else None
        if not from_status:
            return False
        if not await self._transition(order.id, from_status, "refunded"):
            return False
        order.status = "refunded"
        order.failure_reason = reason or order.failure_reason
        user = await self.session.get(User, order.user_id)
        granted_amount = await self._granted_credit_for_order(order)
        request_id = f"revoke-{order.number}"
        try:
            await self.hproxy.revoke_customer_credit(
                granted_amount, request_id=request_id,
                reseller_customer_id=self.reseller_customer_id(user),
                note=f"Reembolso pedido {order.number}",
            )
            await self._record_provider_txn(
                kind="credit_revoke", external_ref=request_id, order=order,
                amount_cents=-granted_amount, user_id=user.id if user else None,
                description="Reversión de crédito por reembolso (direction=revoke)",
            )
        except RevokeExceedsCredit as exc:
            # Oficial: la reversión supera el crédito restante y el cuerpo
            # nombra la cifra. Se conserva el pedido reembolsado localmente y
            # el admin decide la corrección manual con el dato exacto.
            await self.notifier.admin_alert(
                f"⚠️ Reembolso de {order.number}: la cuenta de aprovisionamiento rechazó la reversión "
                f"(revoke_exceeds_credit): {exc}. Crédito realmente abonado: {fmt_usd(granted_amount)}."
            )
        except HProxyError as exc:
            await self.notifier.admin_alert(
                f"⚠️ Reembolso de {order.number}: no se pudo revocar el crédito en la cuenta de aprovisionamiento: {exc}"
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
            data={"number": order.number, "reason": reason, "revoked_credit_cents": granted_amount},
        )
        return True

    async def _granted_credit_for_order(self, order: Order) -> int:
        """Suma del crédito REALMENTE abonado a este pedido (provider_txn).

        Fallback histórico: los pedidos anteriores a v1.6.10 abonaban el
        precio de venta completo (order.total_cents).
        """
        from app.db.models import ProviderTransaction

        res = await self.session.execute(
            select(func.coalesce(func.sum(ProviderTransaction.amount_cents), 0)).where(
                ProviderTransaction.provider == "hproxy",
                ProviderTransaction.order_id == order.id,
                ProviderTransaction.kind == "credit_grant",
            )
        )
        total = int(res.scalar_one() or 0)
        return total if total > 0 else int(order.total_cents)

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
        payload: dict | None = None,
    ) -> None:
        """Persiste un movimiento del proveedor — IDEMPOTENTE por (kind, ref).

        BUG-05: una reejecución (reinicio, conciliador, reintento admin) no
        debe duplicar asientos: si ya existe la fila con el mismo
        (provider, kind, external_ref) se ACTUALIZA en su lugar (la cifra
        y el payload pueden completarse cuando la primera pasada crashó
        antes de conocer el resultado).
        """
        from app.db.models import ProviderTransaction

        res = await self.session.execute(
            select(ProviderTransaction).where(
                ProviderTransaction.provider == "hproxy",
                ProviderTransaction.kind == kind,
                ProviderTransaction.external_ref == external_ref,
                ProviderTransaction.order_id == order.id,
            )
        )
        existing = res.scalars().first()
        balance = await self.svc.get_provider_balance_cents()
        if existing is not None:
            existing.amount_cents = int(amount_cents)
            existing.balance_after_cents = balance
            existing.description = description
            if payload is not None:
                merged = dict(existing.payload or {})
                merged.update(payload)
                existing.payload = merged
            await self.session.flush()
            return
        self.session.add(
            ProviderTransaction(
                provider="hproxy", kind=kind, external_ref=external_ref,
                order_id=order.id, user_id=user_id,
                amount_cents=amount_cents, currency="USD",
                balance_after_cents=balance,
                description=description,
                payload=payload,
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
