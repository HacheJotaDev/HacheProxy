"""Pruebas unitarias del motor de precios (recargo 100%, personalizados, redondeos)."""

from decimal import Decimal

import pytest

from app.money import apply_markup, decimal_to_cents, fmt_usd, is_partial, parse_percent, parse_usd_amount, price_with_fees
from app.services.pricing import BelowMinProfit


def test_markup_100_doubling_spec_examples():
    # Ejemplos del enunciado: 0.50→1.00, 1.25→2.50, 3.00→6.00, 10.00→20.00
    assert apply_markup(50, 100) == 100
    assert apply_markup(125, 100) == 250
    assert apply_markup(300, 100) == 600
    assert apply_markup(1000, 100) == 2000


def test_custom_markup():
    assert apply_markup(100, Decimal("75")) == 175
    assert apply_markup(100, Decimal("12.5")) == 113  # 112.5 → HALF_UP → 113
    assert apply_markup(100, 0) == 100


def test_rounding_half_up_to_cent():
    # 0.33 USD con 50% = 0.495 USD → 49.5 céntimos → 50 (HALF_UP)
    assert apply_markup(33, Decimal("50")) == 50
    # 0.31 con 50% = 46.5 → 47
    assert apply_markup(31, Decimal("50")) == 47


def test_price_with_fees_rounds_up():
    # 100.00 / 0.95 = 105.2631… → 10527 céntimos (techo)
    assert price_with_fees(10000, Decimal("5")) == 10527
    assert price_with_fees(10000, Decimal("0")) == 10000
    with pytest.raises(ValueError):
        price_with_fees(10000, Decimal("100"))


def test_decimal_to_cents_and_format():
    assert decimal_to_cents(Decimal("12.50")) == 1250
    assert decimal_to_cents(Decimal("0.005")) == 1  # HALF_UP
    assert fmt_usd(123456) == "$1,234.56"


def test_parse_helpers():
    assert parse_usd_amount("$12.50") == 1250
    assert parse_usd_amount("12,50") == 1250
    assert parse_usd_amount("abc") is None
    assert parse_percent("100") == Decimal("100")
    assert parse_percent("12.5%") == Decimal("12.5")
    assert parse_percent("-5") is None


def test_is_partial():
    assert is_partial(1000, 500) is True
    assert is_partial(1000, 1000) is False
    assert is_partial(1000, None) is False
    assert is_partial(1000, 0) is False


@pytest.mark.asyncio
async def test_quote_resale_cost_has_no_double_markup(env):
    """El catálogo de reventa ya trae el precio final: NO se recarga de nuevo."""
    from app.services.pricing import PricingService
    from app.services.settings_service import SettingsService

    async with env.sm() as session:
        svc = SettingsService(session, env.settings)
        await svc.set("estimated_fee_percent", "0")  # sin comisión estimada para este escenario
        pricing = PricingService(session, env.settings, svc)
        from app.db.models import Product

        product = Product(
            provider="hproxy", provider_product_id="x", category="residential",
            name="X", shape="per_gb", unit="GB",
            cost_cents=100, cost_is_final_resale=True, min_quantity=1,
        )
        session.add(product)
        await session.flush()
        quote = await pricing.quote(product, 2)
        assert quote.total_cents == 200  # costo tal cual, sin recargo
        assert quote.markup_percent == 0


@pytest.mark.asyncio
async def test_min_profit_guard_blocks_marginless_sale_with_fees(env):
    """Vender a costo con comisión estimada > 0 y beneficio mínimo 0 → bloqueado."""
    from app.services.pricing import PricingService
    from app.services.settings_service import SettingsService
    from app.db.models import Product

    async with env.sm() as session:
        svc = SettingsService(session, env.settings)
        await svc.set("estimated_fee_percent", "0.50")
        pricing = PricingService(session, env.settings, svc)
        product = Product(
            provider="hproxy", provider_product_id="y", category="residential",
            name="Y", shape="per_gb", unit="GB",
            cost_cents=100, cost_is_final_resale=True, min_quantity=1,
        )
        session.add(product)
        await session.flush()
        with pytest.raises(BelowMinProfit):
            await pricing.quote(product, 1)
