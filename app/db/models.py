"""Modelos SQLAlchemy 2.0 — esquema normalizado de HJ Proxy Store.

Tablas: users, products, pricing_rules, orders, payments, provider_transactions,
financial_ledger, webhook_events, admin_settings, audit_logs, support_tickets,
abuse_reports.

Principios financieros:
- Dinero SIEMPRE en céntimos enteros (int). Nunca float.
- El libro contable (financial_ledger) es inmutable: las correcciones se hacen
  con movimientos compensatorios (reversal_of_id), nunca borrando registros.
- Idempotencia por claves únicas (invoice_id, payment_id, number, dedup_key).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    false as sa_false,
    true as sa_true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType

# ---------------------------------------------------------------- Constantes

USER_ROLES = ("client", "admin")
USER_STATUSES = ("active", "suspended")
PRODUCT_SHAPES = ("per_gb", "per_ip", "tier")  # por GB / por IP dedicada / por nivel (Mbps)
RULE_SCOPES = ("global", "category", "product")
ORDER_STATUSES = (
    "awaiting_payment",  # pedido registrado, esperando pago verificado
    "paid",              # pago verificado contra NOWPayments
    "provisioning",      # aprovisionando en HProxy
    "completed",         # entregado
    "failed",
    "cancelled",
    "refunded",
    "review",            # requiere revisión humana (abuso, incidencia, costo, incertidumbre)
)
PAYMENT_FINAL_OK = ("finished", "confirmed", "sending")
PAYMENT_FINAL_BAD = ("failed", "expired", "refunded")
LEDGER_TYPES = ("revenue", "cost", "fee", "refund", "adjustment")
PROVIDER_TXN_KINDS = (
    "balance_snapshot", "credit_grant", "credit_revoke",
    "order_charge", "order_refund",
)


def _ts():
    return func.now()


# ---------------------------------------------------------------- Tablas


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    full_name: Mapped[str | None] = mapped_column(String(120))
    language: Mapped[str] = mapped_column(String(8), default="es")
    role: Mapped[str] = mapped_column(String(16), default="client")
    status: Mapped[str] = mapped_column(String(16), default="active")
    suspension_reason: Mapped[str | None] = mapped_column(Text)
    terms_accepted_version: Mapped[str | None] = mapped_column(String(16))
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    total_orders: Mapped[int] = mapped_column(Integer, default=0)
    total_spent_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("provider", "provider_product_id", name="uq_products_provider_pid"),
        Index("ix_products_category_enabled", "category", "enabled"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), default="hproxy")
    provider_product_id: Mapped[str] = mapped_column(String(64), nullable=False)
    family: Mapped[str | None] = mapped_column(String(32))  # residential/isp/ipv4/ipv6/datacenter/mobile
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str | None] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    shape: Mapped[str] = mapped_column(String(16), default="per_gb")
    unit: Mapped[str] = mapped_column(String(16), default="GB")
    # v1.4.0 (BUG-01): ciclo de vida según el proveedor (state oficial del
    # ProductDto): active | parked | retired. «retired» = retirado del listado
    # remoto: se conserva la fila (historial/clave foránea) pero desaparece
    # de los menús comerciales y administrativos ordinarios.
    state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # v1.4.0 (BUG-01): coste unitario TRI-STATE en céntimos. NULL =
    # «pendiente de verificar» (la spec no publica coste en /products: se
    # verifica contra el price door). 0 solo si el proveedor lo declara 0.
    # Antes un coste ausente se interpretaba como 0 → catálogo a $0.00.
    cost_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Precio público del proveedor (listCents) por unidad, si se conoce.
    list_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Momento de la última verificación del coste contra el proveedor.
    cost_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cost_currency: Mapped[str] = mapped_column(String(8), default="USD")
    # Guardia anti doble recargo: si el proveedor ya da precio final de reventa, no se recarga.
    cost_is_final_resale: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    min_quantity: Mapped[int] = mapped_column(Integer, default=1)
    max_quantity: Mapped[int | None] = mapped_column(Integer)
    step_quantity: Mapped[int] = mapped_column(Integer, default=1)
    available: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    # Un producto solo se vende si el admin lo habilita explícitamente.
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    # v1.6.4: precio de venta por unidad fijado DIRECTAMENTE por el dueño
    # (Catálogo → 💰 Precio). NULL = precio automático (costo + recargo
    # vigente). El precio directo es EXACTO: lo que el dueño fija es lo que
    # el cliente paga por unidad.
    price_override_cents: Mapped[int | None] = mapped_column(Integer)
    min_price_cents: Mapped[int | None] = mapped_column(Integer)
    meta: Mapped[dict] = mapped_column(JSONType(), default=dict)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )


class PricingRule(Base):
    __tablename__ = "pricing_rules"
    __table_args__ = (Index("ix_pricing_rules_scope", "scope", "category", "product_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)  # global|category|product
    category: Mapped[str | None] = mapped_column(String(32))
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    markup_percent: Mapped[Decimal | None] = mapped_column(Numeric(7, 2))
    min_price_cents: Mapped[int | None] = mapped_column(Integer)
    include_fees: Mapped[bool | None] = mapped_column(Boolean)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_user_status", "user_id", "status"),
        Index("ix_orders_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    provider_product_id: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_label: Mapped[str] = mapped_column(String(16), default="GB")
    country: Mapped[str | None] = mapped_column(String(8))       # solo per_ip (alpha-3)
    period_days: Mapped[int | None] = mapped_column(Integer)     # solo per_ip
    # Cotización congelada en el momento de aceptar las condiciones
    unit_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    subtotal_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_estimate_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_quote_cents: Mapped[int] = mapped_column(Integer, nullable=False)  # costo proveedor cotizado (total)
    markup_percent: Mapped[Decimal] = mapped_column(Numeric(7, 2), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(24), default="awaiting_payment", nullable=False)
    terms_version: Mapped[str | None] = mapped_column(String(16))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_order_id: Mapped[str | None] = mapped_column(String(64), index=True)
    provider_status: Mapped[str | None] = mapped_column(String(24))
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    # v1.6.10 (BUG-01/BUG-04): importes del proveedor SEPARADOS del precio
    # histórico de venta (total_cents/cost_quote_cents NUNCA se modifican).
    # - provider_amount_cents: amountCents oficial de la orden HProxy — el
    #   débito al CRÉDITO del cliente final a nuestros precios de panel.
    # - provider_cost_cents: yourCostCents verificado al aprovisionar — el
    #   débito a NUESTRO balance de revendedor (fuente del asiento de coste).
    provider_amount_cents: Mapped[int | None] = mapped_column(Integer)
    provider_cost_cents: Mapped[int | None] = mapped_column(Integer)
    result: Mapped[dict | None] = mapped_column(JSONType())      # entrega (cifrada si hay DATA_ENCRYPTION_KEY)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    review_reason: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (Index("ix_payments_status_final", "payment_status", "is_final"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), default="nowpayments")
    invoice_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    payment_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    pay_currency: Mapped[str | None] = mapped_column(String(16))
    invoice_url: Mapped[str | None] = mapped_column(Text)
    price_amount_usd_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    invoice_status: Mapped[str | None] = mapped_column(String(24))
    payment_status: Mapped[str | None] = mapped_column(String(24))
    actually_paid: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    pay_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    received_usd_cents: Mapped[int | None] = mapped_column(Integer)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_payload: Mapped[dict | None] = mapped_column(JSONType())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )


class ProviderTransaction(Base):
    """Movimientos en la cuenta del proveedor HProxy (balance de revendedor)."""

    __tablename__ = "provider_transactions"
    __table_args__ = (
        Index("ix_provider_txn_prov_created", "provider", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), default="hproxy", nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    external_ref: Mapped[str | None] = mapped_column(String(100))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)  # con signo
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    description: Mapped[str] = mapped_column(String(200), default="")
    balance_after_cents: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict | None] = mapped_column(JSONType())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())


class LedgerEntry(Base):
    """Libro contable inmutable: permite reconstruir ingresos, costos, comisiones y devoluciones."""

    __tablename__ = "financial_ledger"
    __table_args__ = (Index("ix_ledger_type_created", "entry_type", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_type: Mapped[str] = mapped_column(String(16), nullable=False)  # revenue|cost|fee|refund|adjustment
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"))
    debit_cents: Mapped[int] = mapped_column(Integer, default=0)
    credit_cents: Mapped[int] = mapped_column(Integer, default=0)
    description: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(32), default="system")
    reversal_of_id: Mapped[int | None] = mapped_column(ForeignKey("financial_ledger.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("source", "dedup_key", name="uq_webhook_dedup"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)  # nowpayments|hproxy
    event_type: Mapped[str | None] = mapped_column(String(32))
    external_id: Mapped[str | None] = mapped_column(String(64))
    dedup_key: Mapped[str] = mapped_column(String(64), nullable=False)
    signature_valid: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    payload: Mapped[dict] = mapped_column(JSONType(), default=dict)
    status: Mapped[str] = mapped_column(String(16), default="received")  # received|processed|ignored|failed
    error: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AdminSetting(Base):
    __tablename__ = "admin_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict | object] = mapped_column(JSONType(), nullable=False)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_entity", "entity_type", "entity_id"),
        Index("ix_audit_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)  # admin|system|client
    actor_id: Mapped[int | None] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(32))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[dict | None] = mapped_column(JSONType())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())


class SupportTicket(Base):
    __tablename__ = "support_tickets"
    __table_args__ = (Index("ix_tickets_status", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    subject: Mapped[str] = mapped_column(String(120), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|answered|closed
    admin_reply: Mapped[str | None] = mapped_column(Text)
    handled_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )


class AbuseReport(Base):
    __tablename__ = "abuse_reports"
    __table_args__ = (Index("ix_abuse_status", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporter_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    subject_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    category: Mapped[str] = mapped_column(String(24), nullable=False)  # fraud|spam|scanning|other
    details: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|reviewing|resolved|dismissed
    resolution: Mapped[str | None] = mapped_column(Text)
    handled_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_ts())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_ts(), onupdate=_ts()
    )
