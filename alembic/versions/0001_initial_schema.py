"""Esquema inicial de HJ Proxy Store v1.0.1

12 tablas: users, products, pricing_rules, orders, payments,
provider_transactions, financial_ledger, webhook_events, admin_settings,
audit_logs, support_tickets, abuse_reports.

v1.0.1: defaults booleanos con sa.true()/sa.false() (PostgreSQL rechaza
`DEFAULT 1` en columnas BOOLEAN; SQLite los aceptaba por tipado dinámico).

Revision ID: 0001
Revises:
Create Date: 2026-11-30
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def JSONT():
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.String(64)),
        sa.Column("full_name", sa.String(120)),
        sa.Column("language", sa.String(8), nullable=False, server_default="es"),
        sa.Column("role", sa.String(16), nullable=False, server_default="client"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("suspension_reason", sa.Text()),
        sa.Column("terms_accepted_version", sa.String(16)),
        sa.Column("terms_accepted_at", sa.DateTime(timezone=True)),
        sa.Column("total_orders", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_spent_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_users_telegram_id", "users", ["telegram_id"], unique=True)

    op.create_table(
        "products",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(16), nullable=False, server_default="hproxy"),
        sa.Column("provider_product_id", sa.String(64), nullable=False),
        sa.Column("family", sa.String(32)),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("name", sa.String(120)),
        sa.Column("description", sa.Text()),
        sa.Column("shape", sa.String(16), nullable=False, server_default="per_gb"),
        sa.Column("unit", sa.String(16), nullable=False, server_default="GB"),
        sa.Column("cost_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_currency", sa.String(8), nullable=False, server_default="USD"),
        sa.Column("cost_is_final_resale", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("min_quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_quantity", sa.Integer()),
        sa.Column("step_quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("markup_override_percent", sa.Numeric(7, 2)),
        sa.Column("min_price_cents", sa.Integer()),
        sa.Column("meta", JSONT()),
        sa.Column("last_synced_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("provider", "provider_product_id", name="uq_products_provider_pid"),
    )
    op.create_index("ix_products_category_enabled", "products", ["category", "enabled"])

    op.create_table(
        "pricing_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("category", sa.String(32)),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="CASCADE")),
        sa.Column("markup_percent", sa.Numeric(7, 2)),
        sa.Column("min_price_cents", sa.Integer()),
        sa.Column("include_fees", sa.Boolean()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_by", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_pricing_rules_scope", "pricing_rules", ["scope", "category", "product_id"])

    op.create_table(
        "orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("number", sa.String(32), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("provider_product_id", sa.String(64), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_label", sa.String(16), nullable=False, server_default="GB"),
        sa.Column("country", sa.String(8)),
        sa.Column("period_days", sa.Integer()),
        sa.Column("unit_price_cents", sa.Integer(), nullable=False),
        sa.Column("subtotal_cents", sa.Integer(), nullable=False),
        sa.Column("fee_estimate_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_cents", sa.Integer(), nullable=False),
        sa.Column("cost_quote_cents", sa.Integer(), nullable=False),
        sa.Column("markup_percent", sa.Numeric(7, 2), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
        sa.Column("status", sa.String(24), nullable=False, server_default="awaiting_payment"),
        sa.Column("terms_version", sa.String(16)),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("provider_order_id", sa.String(64)),
        sa.Column("provider_status", sa.String(24)),
        sa.Column("idempotency_key", sa.String(64)),
        sa.Column("result", JSONT()),
        sa.Column("failure_reason", sa.Text()),
        sa.Column("review_reason", sa.Text()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("number", name="uq_orders_number"),
        sa.UniqueConstraint("idempotency_key", name="uq_orders_idempotency"),
    )
    op.create_index("ix_orders_user_status", "orders", ["user_id", "status"])
    op.create_index("ix_orders_status_created", "orders", ["status", "created_at"])
    op.create_index("ix_orders_provider_order_id", "orders", ["provider_order_id"])

    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False, server_default="nowpayments"),
        sa.Column("invoice_id", sa.String(64)),
        sa.Column("payment_id", sa.String(64)),
        sa.Column("pay_currency", sa.String(16)),
        sa.Column("invoice_url", sa.Text()),
        sa.Column("price_amount_usd_cents", sa.Integer(), nullable=False),
        sa.Column("invoice_status", sa.String(24)),
        sa.Column("payment_status", sa.String(24)),
        sa.Column("actually_paid", sa.Numeric(20, 8)),
        sa.Column("pay_amount", sa.Numeric(20, 8)),
        sa.Column("received_usd_cents", sa.Integer()),
        sa.Column("is_final", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("paid_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("raw_payload", JSONT()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("invoice_id", name="uq_payments_invoice"),
        sa.UniqueConstraint("payment_id", name="uq_payments_payment"),
    )
    op.create_index("ix_payments_order_id", "payments", ["order_id"])
    op.create_index("ix_payments_status_final", "payments", ["payment_status", "is_final"])

    op.create_table(
        "provider_transactions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(16), nullable=False, server_default="hproxy"),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("external_ref", sa.String(100)),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id")),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("amount_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
        sa.Column("description", sa.String(200), nullable=False, server_default=""),
        sa.Column("balance_after_cents", sa.Integer()),
        sa.Column("payload", JSONT()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_provider_txn_prov_created", "provider_transactions", ["provider", "created_at"])

    op.create_table(
        "financial_ledger",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entry_type", sa.String(16), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id")),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id")),
        sa.Column("debit_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("credit_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("description", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(32), nullable=False, server_default="system"),
        sa.Column("reversal_of_id", sa.Integer(), sa.ForeignKey("financial_ledger.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_ledger_type_created", "financial_ledger", ["entry_type", "created_at"])
    op.create_index("ix_ledger_order_id", "financial_ledger", ["order_id"])

    op.create_table(
        "webhook_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("event_type", sa.String(32)),
        sa.Column("external_id", sa.String(64)),
        sa.Column("dedup_key", sa.String(64), nullable=False),
        sa.Column("signature_valid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("payload", JSONT()),
        sa.Column("status", sa.String(16), nullable=False, server_default="received"),
        sa.Column("error", sa.Text()),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("source", "dedup_key", name="uq_webhook_dedup"),
    )

    op.create_table(
        "admin_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", JSONT(), nullable=False),
        sa.Column("updated_by", sa.BigInteger()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.BigInteger()),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(32)),
        sa.Column("entity_id", sa.String(64)),
        sa.Column("data", JSONT()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_audit_entity", "audit_logs", ["entity_type", "entity_id"])
    op.create_index("ix_audit_created", "audit_logs", ["created_at"])

    op.create_table(
        "support_tickets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("subject", sa.String(120), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("admin_reply", sa.Text()),
        sa.Column("handled_by", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_tickets_status", "support_tickets", ["status"])

    op.create_table(
        "abuse_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reporter_user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id")),
        sa.Column("subject_user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("category", sa.String(24), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("resolution", sa.Text()),
        sa.Column("handled_by", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_abuse_status", "abuse_reports", ["status"])


def downgrade() -> None:
    for table in (
        "abuse_reports", "support_tickets", "audit_logs", "admin_settings",
        "webhook_events", "financial_ledger", "provider_transactions", "payments",
        "orders", "pricing_rules", "products", "users",
    ):
        op.drop_table(table)
