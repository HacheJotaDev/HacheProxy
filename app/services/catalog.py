"""Catálogo dinámico desde la API oficial de HProxy.

- Nada de precios fijos en el código: todo se sincroniza del proveedor.
- Solo se venden categorías autorizadas y productos habilitados por el admin.
- Los productos nuevos llegan DESHABILITADOS hasta aprobación explícita.
- Si el proveedor retira un producto, se marca «retired» (fila conservada:
-  historial y claves foráneas intactas) y desaparece de los menús.
- v1.4.0 (BUG-01): el coste unitario es TRI-STATE. GET /products no publica
  coste alguno en el nivel superior (spec ProductDto): un coste desconocido
  es NULL («pendiente de verificar») y se verifica contra el price door
  (GET /price). NULL nunca se interpreta como 0 y sin coste verificado el
  producto no es comercializable.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.config import Settings
from app.db.models import Product
from app.integrations.hproxy import HProxyError, ProviderProduct
from app.integrations.hproxy.schemas import CostReportRow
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

# Estados oficiales del ProductDto (docs + spec).
ACTIVE_STATES = {None, "active"}   # ausente = activo (compatibilidad aditiva)
RETIRED_STATE = "retired"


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
        """Sincroniza el catálogo con el proveedor. Devuelve un resumen.

        v1.4.0: el coste llega como tri-state del proveedor (None = pendiente
        de verificar contra el price door); quien ausente en el listado remoto
        se marca «retired» (la fila NO se borra: conserva historial y FK).
        """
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
            sellable_state = (
                rp.available
                and rp.state in ACTIVE_STATES
                # v1.2.0 — campo oficial botShelf: los productos
                # fuera del estante del bot no se venden aquí.
                and rp.bot_shelf
            )
            fields = {
                "family": rp.family,
                "category": cat,
                "name": rp.name,
                "description": rp.description,
                "shape": rp.shape,
                "unit": rp.unit,
                "state": rp.state or "active",
                "min_quantity": rp.min_quantity,
                "max_quantity": rp.max_quantity,
                "available": sellable_state,
                "last_synced_at": now,
            }
            # v1.8.1 (BUG-SYNC-1): el listado GET /products NO publica coste
            # (tri-state, None = «pendiente»). Antes la sincronización
            # machacaba cost_cents/list_cents/cost_verified_at con None y
            # «Sincronizar» borraba TODOS los precios verificados: la tienda
            # quedaba entera «sin precio». Ahora el coste solo se toca si el
            # listado lo trajo de verdad; si no, se conserva el verificado
            # contra el price door (verify_costs) y su sello horario.
            if rp.cost_cents is not None:
                fields.update({
                    "cost_cents": rp.cost_cents,
                    "list_cents": rp.list_cents,
                    "cost_is_final_resale": rp.cost_is_final_resale,
                    "cost_verified_at": now,
                })
            # v1.4.0 (BUG-02): allowedQuantities (tamaños de pack oficiales) se
            # conservan en meta para el catálogo y el informe de costes.
            allowed = [int(q) for q in (rp.allowed_quantities or [])]
            row = existing.get(rp.product_id)
            if row is None:
                row = Product(
                    provider="hproxy",
                    provider_product_id=rp.product_id,
                    enabled=False,  # nuevos productos: requieren aprobación del admin
                    meta={
                        "raw_first_seen": rp.raw if isinstance(rp.raw, dict) else {},
                        "allowed_quantities": allowed,
                    },
                    **fields,
                )
                self.session.add(row)
                created += 1
            else:
                for key, value in fields.items():
                    setattr(row, key, value)
                row.meta = {**(row.meta or {}), "allowed_quantities": allowed}
                updated += 1
        # Productos que ya no aparecen en el proveedor: RETIRADOS (fila
        # conservada — nunca se rompe una clave foránea de un pedido histórico).
        for pid, row in existing.items():
            if pid not in seen_ids:
                row.state = RETIRED_STATE
                row.available = False
                row.last_synced_at = now
                updated += 1
        # v1.8.2 (BUG-SYNC-4): deduplicación por nombre visible. El proveedor
        # puede listar dos productos con el MISMO nombre (o el histórico local
        # quedó doble tras un cambio de id del proveedor): la tienda mostraba
        # «Mobile Proxies» DOS veces — uno pausado y uno activo. Se conserva
        # la MEJOR fila (activa, disponible, con precio directo/costo
        # verificado; desempate por id) y las demás se retiran con el motivo
        # en meta (fila conservada: pedidos históricos intactos). La
        # agrupación es nombre+unidad+forma: mismo nombre en unidad distinta
        # SON productos distintos y no se tocan.
        rows_locales = list((await self.session.execute(select(Product))).scalars())
        grupos: dict[tuple[str, str, str], list[Product]] = {}
        for row in rows_locales:
            if row.state == RETIRED_STATE:
                continue
            nombre = " ".join(unicodedata.normalize("NFKC", row.name or "").casefold().split())
            clave = (nombre, (row.unit or "").strip().casefold(), (row.shape or "").strip().casefold())
            grupos.setdefault(clave, []).append(row)
        fusionados = 0
        nombres_fusionados: list[str] = []
        for filas in grupos.values():
            if len(filas) < 2:
                continue
            keep = max(filas, key=lambda p: (
                bool(p.enabled),
                bool(p.available),
                p.price_override_cents is not None,
                p.cost_cents is not None,
                p.id,
            ))
            for dup in filas:
                if dup is keep:
                    continue
                dup.state = RETIRED_STATE
                dup.available = False
                dup.enabled = False
                dup.meta = {**(dup.meta or {}), "duplicado_de": keep.provider_product_id}
                dup.last_synced_at = now
                fusionados += 1
                nombres_fusionados.append(dup.name or dup.provider_product_id)
        if fusionados:
            logger.info(
                "Sincronización fusionó %d producto(s) duplicado(s): %s",
                fusionados, ", ".join(sorted(set(nombres_fusionados))),
            )
        await self.session.flush()
        await audit.log(
            self.session, "catalog.synced", actor_type="system",
            entity_type="catalog",
            data={
                "created": created, "updated": updated, "remote": len(remote),
                "merged_duplicates": fusionados,
            },
        )
        return {
            "ok": True,
            "created": created,
            "updated": updated,
            "remote": len(remote),
            "fusionados": fusionados,
            "duplicados": sorted(set(nombres_fusionados))[:5],
        }

    # ------------------------------------------------- verificación de costes

    async def verify_costs(self, provider, actor_id: int | None = None) -> dict:
        """v1.4.0 (BUG-01): verifica el coste unitario de cada producto.

        Consulta de SOLO LECTURA contra el price door oficial: una cotización
        GET /price con la cantidad mínima (productos por dirección: país y
        periodo por defecto USA/30d). «yourCostCents» es la tarifa negociada
        que nos debit; «listCents», el precio público del proveedor. Si un
        producto no responde, su coste queda «pendiente de verificar» (NULL):
        sin coste verificado no hay comercialización.
        """
        rows = list((await self.session.execute(select(Product))).scalars())
        now = datetime.now(timezone.utc)
        verified = pending = failed = 0
        errors: list[str] = []
        for row in rows:
            if row.state == RETIRED_STATE or not row.available:
                continue
            quote, failure = await self._quote_for_verification(provider, row)
            if quote is None:
                failed += 1
                errors.append(f"{row.provider_product_id}: {failure}")
                # v1.4.1: la CAUSA queda persistida POR PRODUCTO — el informe
                # de costos nombra el producto y por qué sigue pendiente.
                row.meta = {
                    **(row.meta or {}),
                    "cost_verification_error": failure[:200],
                }
                continue
            qty = max(1, int(quote.quantity or row.min_quantity or 1))
            unit = int(quote.total_cents) // qty if quote.total_cents else None
            if unit is None or unit <= 0:
                # Un coste 0/nulo del price door NO es un coste válido:
                # queda pendiente (jamás $0.00 comercializable).
                pending += 1
                failure = "price door sin coste unitario reconocible (yourCostCents ausente o 0)"
                errors.append(f"{row.provider_product_id}: {failure}")
                row.meta = {**(row.meta or {}), "cost_verification_error": failure}
                continue
            row.cost_cents = unit
            row.list_cents = quote.list_cents if quote.list_cents and quote.list_cents > 0 else None
            row.cost_verified_at = now
            if (row.meta or {}).get("cost_verification_error"):
                # Verificado: se limpia la causa del intento fallido anterior.
                row.meta = {k: v for k, v in (row.meta or {}).items() if k != "cost_verification_error"}
            verified += 1
        await self.session.flush()
        await audit.log(
            self.session, "catalog.costs_verified", actor_type="system" if actor_id is None else "admin",
            actor_id=actor_id, entity_type="catalog",
            data={"verified": verified, "pending": pending, "failed": failed},
        )
        return {"verified": verified, "pending": pending, "failed": failed, "errors": errors[:10]}

    async def _quote_for_verification(self, provider, row: Product):
        """Cotización de verificación con REINTENTOS oficiales (v1.4.1).

        El price door exige país/periodo en los productos por dirección; la
        forma del producto es una heurística y puede clasificar mal. Estrategia:
        1. Intento según la forma (per_ip → USA/30 días; resto → cantidad sola).
        2. Si falla y fue SIN país: reintentar con país/periodo (forma mal
           clasificada — per-GB/per-IP).
        3. Si falla y fue CON país: consultar GET /products/{id}/options y
           reintentar con el PRIMER PAÍS disponible (el producto puede no
           venderse en USA) y su primer periodo.
        Devuelve (quote, None) o (None, causa). Solo consultas GET.
        """
        pid = row.provider_product_id
        qty = max(1, int(row.min_quantity or 1))
        first_error = ""
        per_ip = row.shape == "per_ip"
        # 1) Intento según la forma.
        try:
            if per_ip:
                return await provider.quote_price(pid, qty, country="USA", period_days=30), None
            return await provider.quote_price(pid, qty), None
        except HProxyError as exc:
            first_error = str(exc)
        # 2) La forma puede mentir: reintentar con país/periodo por defecto
        #    (solo si el primer intento fue SIN país: no repetir el mismo fallo).
        if not per_ip:
            try:
                return await provider.quote_price(pid, qty, country="USA", period_days=30), None
            except HProxyError:
                pass
        # 3) Sin USA a la venta: primer país disponible del configurador
        #    oficial (GET /products/{id}/options) y su primer periodo.
        try:
            options = await provider.product_options(pid)
            countries = (options or {}).get("countries") or []
            country = None
            for c in countries:
                if isinstance(c, dict) and c.get("alpha3"):
                    country = str(c["alpha3"])
                    break
                elif isinstance(c, str):
                    country = c
                    break
            periods = (options or {}).get("periods") or []
            period = None
            for pd in periods:
                if isinstance(pd, dict) and str(pd.get("days", "")).isdigit():
                    period = int(pd["days"])
                    break
                elif isinstance(pd, int):
                    period = pd
                    break
            if country:
                return (
                    await provider.quote_price(pid, qty, country=country, period_days=period),
                    None,
                )
        except HProxyError:
            pass
        return None, first_error[:160] or "el price door no respondió con una cotización"

    async def costs_report(self, provider) -> list[CostReportRow]:
        """v1.4.0 (BUG-02): informe COMPLETO de costes comerciales.

        Solo lectura (GET /price + /price-list + /options). Cada fila:
        nombre, identificador, unidad, coste de revendedor verificado
        (yourCostCents), precio público del proveedor (listCents), cantidad
        mínima, cantidades permitidas, disponibilidad y — en productos por
        dirección — las variaciones por país y periodo del price-list oficial.
        Lo no verificado viaja como None con su error: NADA se inventa ni se
        estima.
        """
        rows = list(
            (await self.session.execute(select(Product).order_by(Product.category, Product.name))).scalars()
        )
        report: list[CostReportRow] = []
        for row in rows:
            entry = CostReportRow(
                provider_product_id=row.provider_product_id,
                name=row.name,
                unit=row.unit or "—",
                shape=row.shape,
                state=row.state,
                available=bool(row.available),
                min_quantity=int(row.min_quantity or 1),
                max_quantity=row.max_quantity,
                allowed_quantities=[
                    int(q) for q in (row.meta or {}).get("allowed_quantities", [])
                ],
                cost_cents=row.cost_cents,
                list_cents=row.list_cents,
                verified_at=row.cost_verified_at.isoformat() if row.cost_verified_at else None,
                # v1.4.1: causa persistida de por qué sigue pendiente (si hay).
                error=(row.meta or {}).get("cost_verification_error"),
            )
            # Variaciones país/periodo del price-list oficial (solo lectura).
            # Per-GB/tier responden 400 no_price_list: sin variaciones.
            if row.shape == "per_ip" and row.state != RETIRED_STATE:
                try:
                    listing = await provider.price_list(row.provider_product_id, country="USA")
                except HProxyError:
                    listing = None
                if listing is not None:
                    entry.variations = listing.lines
                    if not entry.cost_cents and listing.lines:
                        cheapest = min(
                            (ln for ln in listing.lines if ln.your_cost_cents),
                            key=lambda ln: ln.your_cost_cents, default=None,
                        )
                        if cheapest is not None:
                            entry.cost_cents = cheapest.your_cost_cents
            report.append(entry)
        return report

    # ------------------------------------------------- consultas

    async def get(self, product_db_id: int) -> Product | None:
        return await self.session.get(Product, product_db_id)

    async def get_by_provider_id(self, provider_product_id: str) -> Product | None:
        res = await self.session.execute(
            select(Product).where(Product.provider_product_id == provider_product_id)
        )
        return res.scalar_one_or_none()

    async def list_sellable(self, category: str | None = None) -> list[Product]:
        """Productos comercializables: habilitados, disponibles, NO retirados
        y CON coste verificado (v1.4.0: sin coste verificado no se vende —
        era la puerta a los $0.00)."""
        q = (
            select(Product)
            .where(
                Product.enabled == True,  # noqa: E712
                Product.available == True,  # noqa: E712
                Product.cost_cents.isnot(None),
                Product.state.is_distinct_from(RETIRED_STATE),
            )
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
        """Todos los productos (incluidos retirados), ordenados por id."""
        res = await self.session.execute(select(Product).order_by(Product.id).limit(limit))
        return list(res.scalars())

    async def admin_catalog_page(
        self, page: int = 0, page_size: int = 8, *, include_retired: bool = False
    ) -> tuple[list[Product], int, int]:
        """Página del catálogo administrativo (v1.4.0, BUG-03).

        Devuelve (productos, total, total_pages). Los «retired» se ocultan
        por defect (toggle para verlos): son historial, no catálogo activo.
        El total siempre cuenta TODOS los productos visibles del filtro, no
        solo la página: antes solo se veían «los primeros 12».
        """
        filters = [] if include_retired else [Product.state.is_distinct_from(RETIRED_STATE)]
        total = int(
            (await self.session.execute(select(func.count(Product.id)).where(*filters))).scalar_one()
        )
        total_pages = max(1, -(-total // page_size))
        page = max(0, min(page, total_pages - 1))
        q = select(Product).where(*filters).order_by(Product.id).offset(page * page_size).limit(page_size)
        return list((await self.session.execute(q)).scalars()), total, total_pages

    async def counts(self) -> dict:
        """Recuentos del panel (v1.4.0): totales reales, sin ficción."""
        rows = list((await self.session.execute(select(Product))).scalars())
        return {
            "total": len(rows),
            "available": sum(1 for p in rows if p.available and p.state != RETIRED_STATE),
            "enabled": sum(
                1 for p in rows
                if p.enabled and p.available and p.state != RETIRED_STATE
            ),
            "pending_cost": sum(
                1 for p in rows
                if p.cost_cents is None and p.available and p.state != RETIRED_STATE
            ),
            "retired": sum(1 for p in rows if p.state == RETIRED_STATE),
        }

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

    async def set_price_override(self, product_db_id: int, cents: int | None, actor_id: int | None = None) -> Product | None:
        """v1.6.4: fija el precio de venta por unidad directamente (None =
        automático: costo + recargo vigente). Precio directo = exacto."""
        row = await self.session.get(Product, product_db_id)
        if row is None:
            return None
        row.price_override_cents = cents
        await self.session.flush()
        await audit.log(
            self.session, "product.price_override",
            actor_type="admin", actor_id=actor_id, entity_type="product", entity_id=row.id,
            data={"price_cents": cents, "provider_product_id": row.provider_product_id},
        )
        return row
