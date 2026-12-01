"""v1.6.10 (BUG-01/BUG-04): importes del proveedor separados en orders.

orders:
- provider_amount_cents: amountCents OFICIAL de la orden HProxy — el débito
  al CRÉDITO del cliente final a nuestros precios de panel (la cifra que
  POST /orders exige como expected_amount_cents).
- provider_cost_cents: yourCostCents verificado al aprovisionar — el débito
  a NUESTRO balance de revendedor (fuente del asiento de coste del libro).

Ambas columnas son NULLables y NO destructivas: los importes históricos de
venta (total_cents, cost_quote_cents, unit_price_cents, subtotal_cents) se
conservan EXACTOS en todos los pedidos existentes — nunca se recalculan.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("provider_amount_cents", sa.Integer(), nullable=True))
    op.add_column("orders", sa.Column("provider_cost_cents", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("orders", "provider_cost_cents")
    op.drop_column("orders", "provider_amount_cents")
