"""v1.4.0: coste tri-state + ciclo de vida de productos (BUG-01/BUG-03).

products:
- state (active|parked|retired): ciclo de vida según el proveedor. Los
  productos que el proveedor retira del listado se marcan «retired»: la fila
  se conserva (historial y claves foráneas) pero desaparece de los menús.
- cost_cents pasa a NULLABLE: NULL = «pendiente de verificar» (la spec de
  HProxy no publica coste en GET /products; se verifica contra el price
  door). Los ceros heredados del bug de los $0.00 se convierten en NULL:
  un coste ausente nunca más se interpretará como $0.00.
- list_cents: precio público del proveedor (listCents) por unidad.
- cost_verified_at: momento de la última verificación contra el proveedor.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-30
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("products", sa.Column("state", sa.String(16), nullable=True))
    op.add_column("products", sa.Column("list_cents", sa.Integer(), nullable=True))
    op.add_column("products", sa.Column("cost_verified_at", sa.DateTime(timezone=True), nullable=True))
    # El coste pasa a tri-state. La columna existía NOT NULL DEFAULT 0: se
    # relaja y los ceros heredados (coste ausente malinterpretado, BUG-01)
    # se recalifican como «pendiente de verificar».
    op.alter_column("products", "cost_cents", existing_type=sa.Integer(), nullable=True)
    op.execute("UPDATE products SET cost_cents = NULL WHERE cost_cents = 0")
    # Filas existentes sin estado conocido: las que ya no estén disponibles
    # se recalifican como retiradas (el sync las corregirá en el próximo ciclo).
    op.execute("UPDATE products SET state = CASE WHEN available THEN 'active' ELSE 'retired' END WHERE state IS NULL")


def downgrade() -> None:
    op.execute("UPDATE products SET cost_cents = 0 WHERE cost_cents IS NULL")
    op.alter_column("products", "cost_cents", existing_type=sa.Integer(), nullable=False)
    op.drop_column("products", "cost_verified_at")
    op.drop_column("products", "list_cents")
    op.drop_column("products", "state")
