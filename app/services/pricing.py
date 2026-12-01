"""Motor de precios.

Precedencia del recargo: producto > categoría > global > entorno (MARKUP_PERCENT).
- Si el costo del proveedor ya es precio final de reventa (cost_is_final_resale),
  NO se aplica recargo (guardia anti doble recargo).
- Modo opcional de absorción de comisiones: precio = base / (1 − fee%), redondeo
  hacia arriba (nunca por debajo del objetivo de beneficio).
- Suelo de precio: máximo entre regla de producto, regla de categoría y suelo global.
- Beneficio mínimo: si beneficio estimado < min_profit_cents, la cotización se
  rechaza y el pedido no se crea (se informa al admin).

Distingue: recargo (markup % sobre costo), margen bruto (precio − costo) y
beneficio neto estimado (precio − costo − comisiones estimadas).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select

from app.config import Settings
from app.db.models import PricingRule, Product
from app.money import apply_markup, price_with_fees
from app.services.settings_service import SettingsService


class PricingError(Exception):
    pass


class BelowMinProfit(PricingError):
    """El beneficio estimado queda por debajo del mínimo aceptable."""


@dataclass
class Quote:
    product_id: int
    provider_product_id: str
    quantity: int
    unit_label: str
    shape: str
    country: str | None = None
    period_days: int | None = None
    cost_unit_cents: int = 0
    cost_total_cents: int = 0
    markup_percent: Decimal = Decimal("0")
    rule_source: str = "default"
    unit_price_cents: int = 0
    subtotal_cents: int = 0
    fee_estimate_cents: int = 0
    total_cents: int = 0        # precio final de venta (lo que paga el cliente)
    profit_estimate_cents: int = 0
    notes: list[str] = field(default_factory=list)


@dataclass
class ResolvedRule:
    markup_percent: Decimal | None = None
    min_price_cents: int | None = None
    include_fees: bool | None = None
    source: str = "default"


class PricingService:
    def __init__(self, session, settings: Settings, settings_svc: SettingsService):
        self.session = session
        self.settings = settings
        self.svc = settings_svc

    async def _resolve_rule(self, product: Product) -> ResolvedRule:
        out = ResolvedRule()
        rows = (
            await self.session.execute(
                select(PricingRule).where(
                    PricingRule.enabled == True,  # noqa: E712
                    PricingRule.scope.in_(("global", "category", "product")),
                )
            )
        ).scalars().all()
        by_product = next((r for r in rows if r.scope == "product" and r.product_id == product.id), None)
        by_category = next((r for r in rows if r.scope == "category" and r.category == product.category), None)
        by_global = next((r for r in rows if r.scope == "global"), None)

        chosen = by_product or by_category or by_global
        if chosen is None:
            return out
        out.markup_percent = chosen.markup_percent
        out.min_price_cents = chosen.min_price_cents
        out.include_fees = chosen.include_fees
        out.source = chosen.scope
        return out

    async def unit_price_cents(self, product: Product) -> int | None:
        """Precio de venta por unidad para LISTADOS (v1.6.4): el directo del
        dueño si existe; si no, costo + recargo vigente (regla > global).

        Se recalcula EN CADA render — el precio publicado sigue al panel
        (rotativo, nunca un valor guardado en la sincronización). El importe
        exacto (comisiones y suelo) se fija al cotizar.
        """
        if product.price_override_cents is not None:
            return int(product.price_override_cents)
        if product.cost_cents is None:
            return None
        if product.cost_is_final_resale:
            return int(product.cost_cents)
        rule = await self._resolve_rule(product)
        if rule.markup_percent is not None:
            markup = Decimal(str(rule.markup_percent))
        else:
            markup = await self.svc.get_markup_percent()
        return apply_markup(int(product.cost_cents), markup)

    async def quote(
        self,
        product: Product,
        quantity: int,
        *,
        live_quote=None,
        country: str | None = None,
        period_days: int | None = None,
    ) -> Quote:
        """Calcula la cotización completa de un pedido.

        live_quote: ProviderQuote del proveedor (precio comercial vigente) si
        está disponible; si no, se usa el costo sincronizado del catálogo.
        """
        # Costo comercial vigente
        if live_quote is not None:
            cost_total = int(live_quote.total_cents)
            cost_unit = cost_total // max(1, quantity)
        else:
            # v1.4.0 (BUG-01): sin cotización en vivo, el coste sincronizado
            # debe estar VERIFICADO. NULL = «pendiente de verificar» (la
            # spec no publica coste en /products): jamás se cotiza sobre un
            # coste desconocido reinterpretado como 0.
            if product.cost_cents is None:
                raise PricingError(
                    "Precio pendiente de verificar: el producto no se cotiza ni se "
                    "vende hasta verificar su coste contra el proveedor."
                )
            cost_unit = int(product.cost_cents)
            cost_total = cost_unit * quantity

        fee_percent = await self.svc.get_fee_percent()

        # v1.6.4: PRECIO DIRECTO del dueño — EXACTO. Ni recargo, ni
        # comisiones, ni suelo, ni umbral de beneficio lo mueven: lo que el
        # dueño fija en el Catálogo es lo que el cliente paga por unidad.
        override = product.price_override_cents
        if override is not None:
            price = int(override) * quantity
            markup = Decimal("0")
            source = "precio_directo"
            min_applied = False
        else:
            # Recargo con precedencia y guardia anti doble recargo
            rule = await self._resolve_rule(product)
            if product.cost_is_final_resale:
                markup = Decimal("0")
                source = "resale_final"
            elif rule.markup_percent is not None:
                markup = Decimal(str(rule.markup_percent))
                source = rule.source
            else:
                markup = await self.svc.get_markup_percent()
                source = "global_setting"

            base_price = apply_markup(cost_total, markup)

            # Comisiones (modo opcional) — por regla o configuración global
            include_fees = rule.include_fees if rule.include_fees is not None else await self.svc.get_include_fees()
            price = price_with_fees(base_price, fee_percent) if include_fees else base_price

            # Suelo de precio: producto > regla > global
            floor_candidates = [
                int(product.min_price_cents or 0),
                int(rule.min_price_cents or 0),
                await self.svc.get_price_floor_cents(),
            ]
            floor = max(floor_candidates)
            min_applied = False
            if price < floor:
                price = floor
                min_applied = True

        fee_estimate = int((Decimal(price) * fee_percent / Decimal(100)).to_integral_value(rounding="ROUND_HALF_UP"))
        profit = price - cost_total - fee_estimate

        min_profit = await self.svc.get_min_profit_cents()
        q = Quote(
            product_id=product.id,
            provider_product_id=product.provider_product_id,
            quantity=quantity,
            unit_label=product.unit,
            shape=product.shape,
            country=country,
            period_days=period_days,
            cost_unit_cents=cost_unit,
            cost_total_cents=cost_total,
            markup_percent=markup,
            rule_source=source,
            unit_price_cents=(price // max(1, quantity)) if quantity else price,
            subtotal_cents=price,
            fee_estimate_cents=fee_estimate,
            total_cents=price,
            profit_estimate_cents=profit,
        )
        if min_applied:
            q.notes.append("precio_ajustado_al_suelo")
        # El precio directo es la decisión explícita del dueño: no se
        # bloquea por rentabilidad (el Catálogo ya lo marca con ⚠️ si queda
        # por debajo del costo).
        if override is None and profit < min_profit:
            raise BelowMinProfit(
                f"Beneficio estimado ${profit / 100:.2f} por debajo del mínimo ${min_profit / 100:.2f} "
                f"(producto {product.provider_product_id}, costo {cost_total}c, precio {price}c)"
            )
        return q
