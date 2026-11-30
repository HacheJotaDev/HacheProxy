"""Catálogo dinámico desde la API oficial de HProxy.

- Nada de precios fijos en el código: todo se sincroniza del proveedor.
- Solo se venden categorías autorizadas y productos habilitados por el admin.
- Los productos nuevos llegan DESHABILITADOS hasta aprobación explícita.
- Si el proveedor retira un producto, queda marcado unavailable (nunca se
  promete disponibilidad que el proveedor no respalda).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from app.config import Settings
from app.db.models import Product
from app.integrations.hproxy import HProxyError, ProviderProduct
from app.services import audit
from app.logging_setup import get_logger

logger = get_logger(__name__)

AUTHORIZED_CATEGORIES = {"datacenter", "residential", "isp", "ipv4", "ipv6", "mobile", "other"}

FAMILY_TO_CATEGORY = {
    "residential": "residential",
    "ipv4": "ipv4",
    "ipv6": "ipv6",
    "datacenter": "datacenter",
    "dc": "datacenter",
    "isp": "isp",
    "mobile": "mobile",
}

CATEGORY_LABELS = {
    "residential": "Residencial",
    "isp": "ISP",
    "ipv4": "IPv4",
    "ipv6": "IPv6",
    "datacenter": "Datacenter",
    "mobile": "Móvil",
    "other": "Otros",
}


def category_for(provider_product: ProviderProduct) -> str:
    fam = (provider_product.family or "").lower()
    cat = FAMILY_TO_CATEGORY.get(fam)
    if cat is None:
        # Fallback por forma/unidad: dedicados por IP sin familia clara van a "other"
        cat = "other"
    return cat


class CatalogService:
    def __init__(self, session, settings: Settings):
        self.session = session
        self.settings = settings

    async def sync_catalog(self, provider, actor_id: int | None = None) -> dict:
        """Sincroniza el catálogo con el proveedor. Devuelve un resumen."""
        try:
            remote = await provider.list_products()
        except HProxyError as exc:
            logger.warning("Fallo al sincronizar catálogo: %s", exc)
            return {"ok": False, "error": str(exc)}

        now = datetime.now(timezone.utc)
        existing = {
            p.provider_product_id: p
            for p in (await self.session.execute(select(Product))).scalars()
        }
        created = updated = 0
        seen_ids: set[str] = set()
        for rp in remote:
            if not rp.product_id:
                continue
            seen_ids.add(rp.product_id)
            cat = category_for(rp)
            row = existing.get(rp.product_id)
            if row is None:
                row = Product(
                    provider="hproxy",
                    provider_product_id=rp.product_id,
                    family=rp.family,
                    category=cat,
                    name=rp.name,
                    description=rp.description,
                    shape=rp.shape,
                    unit=rp.unit,
                    cost_cents=rp.cost_cents,
                    cost_is_final_resale=rp.cost_is_final_resale,
                    min_quantity=rp.min_quantity,
                    max_quantity=rp.max_quantity,
                    available=(
                        rp.available
                        and rp.state in (None, "active")
                        # v1.2.0 — campo oficial botShelf: los productos
                        # fuera del estante del bot no se venden aquí.
                        and rp.bot_shelf
                    ),
                    enabled=False,  # nuevos productos: requieren aprobación del admin
                    meta={"raw_first_seen": rp.raw if isinstance(rp.raw, dict) else {}},
                    last_synced_at=now,
                )
                self.session.add(row)
                created += 1
            else:
                row.family = rp.family
                row.category = cat
                row.name = rp.name or row.name
                row.description = rp.description or row.description
                row.shape = rp.shape
                row.unit = rp.unit
                row.cost_cents = rp.cost_cents
                row.cost_is_final_resale = rp.cost_is_final_resale
                row.min_quantity = rp.min_quantity
                row.max_quantity = rp.max_quantity
                row.available = (
                    rp.available
                    and rp.state in (None, "active")
                    and rp.bot_shelf
                )
                row.last_synced_at = now
                updated += 1
        # Productos que ya no aparecen en el proveedor: marcados no disponibles
        for pid, row in existing.items():
            if pid not in seen_ids:
                row.available = False
                row.last_synced_at = now
        await self.session.flush()
        await audit.log(
            self.session, "catalog.synced", actor_type="system",
            entity_type="catalog",
            data={"created": created, "updated": updated, "remote": len(remote)},
        )
        return {"ok": True, "created": created, "updated": updated, "remote": len(remote)}

    async def get(self, product_db_id: int) -> Product | None:
        return await self.session.get(Product, product_db_id)

    async def get_by_provider_id(self, provider_product_id: str) -> Product | None:
        res = await self.session.execute(
            select(Product).where(Product.provider_product_id == provider_product_id)
        )
        return res.scalar_one_or_none()

    async def list_sellable(self, category: str | None = None) -> list[Product]:
        """Productos que el bot puede vender: habilitados, disponibles y con costo."""
        q = (
            select(Product)
            .where(Product.enabled == True, Product.available == True)  # noqa: E712
            .order_by(Product.category, Product.name)
        )
        if category:
            q = q.where(Product.category == category)
        return list((await self.session.execute(q)).scalars())

    async def enabled_categories(self) -> list[str]:
        rows = await self.list_sellable()
        ordered = [c for c in ("residential", "isp", "ipv4", "ipv6", "datacenter", "mobile", "other") if any(p.category == c for p in rows)]
        return ordered

    async def all_products(self, limit: int = 100) -> list[Product]:
        res = await self.session.execute(select(Product).order_by(Product.id).limit(limit))
        return list(res.scalars())

    async def set_enabled(self, product_db_id: int, enabled: bool, actor_id: int | None = None) -> Product | None:
        row = await self.session.get(Product, product_db_id)
        if row is None:
            return None
        row.enabled = enabled
        await self.session.flush()
        await audit.log(
            self.session, "product.enabled" if enabled else "product.disabled",
            actor_type="admin", actor_id=actor_id, entity_type="product", entity_id=row.id,
            data={"provider_product_id": row.provider_product_id},
        )
        return row

    async def set_markup_override(self, product_db_id: int, percent: float | None, actor_id: int | None = None) -> Product | None:
        row = await self.session.get(Product, product_db_id)
        if row is None:
            return None
        row.markup_override_percent = percent
        await self.session.flush()
        await audit.log(
            self.session, "product.markup_override",
            actor_type="admin", actor_id=actor_id, entity_type="product", entity_id=row.id,
            data={"markup_percent": str(percent)},
        )
        return row
