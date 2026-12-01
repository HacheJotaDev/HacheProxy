"""v1.6.4: precio de venta directo por producto (price_override_cents).

products:
- price_override_cents: precio por unidad fijado por el dueño en el panel
  (Catálogo → 💰 Precio). NULL = automático (costo + recargo vigente). El
  precio directo es EXACTO: lo que el dueño fija es lo que el cliente paga.
- DROP markup_override_percent: el «recargo %» por producto NUNCA afectó a
  los precios (el motor solo leía pricing_rules: código muerto) y cede su
  sitio al control de precio directo.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("products", sa.Column("price_override_cents", sa.Integer(), nullable=True))
    op.drop_column("products", "markup_override_percent")


def downgrade() -> None:
    op.add_column("products", sa.Column("markup_override_percent", sa.Numeric(7, 2), nullable=True))
    op.drop_column("products", "price_override_cents")
