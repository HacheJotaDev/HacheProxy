"""Catálogo dinámico, clientes mock y exportación CSV."""

import pytest

from tests.conftest import seed_catalog
from sqlalchemy import select

from app.db.models import Product
from app.services.reports import export_ledger_csv, export_orders_csv


@pytest.mark.asyncio
async def test_catalog_sync_creates_disabled_products(env):
    
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.sync_catalog(env.hp)
        await session.commit()
    assert result["ok"]
    assert result["created"] >= 5  # catálogo mock
    async with env.sm() as session:
        products = (await session.execute(select(Product))).scalars().all()
        categories = {p.category for p in products}
        assert {"residential", "ipv4", "ipv6", "isp"} <= categories
        # Todos empiezan deshabilitados (requieren aprobación del admin)
        assert all(p.enabled is False for p in products)
        # Min quantities respetadas desde el proveedor
        residential = next(p for p in products if p.provider_product_id == "residential-lite")
        assert residential.min_quantity == 1
        assert residential.max_quantity == 500
        assert residential.unit == "GB"


@pytest.mark.asyncio
async def test_catalog_sync_is_idempotent_and_detects_removal(env):
    
    await seed_catalog(env)
    # El proveedor retira productos del listado (v1.4.0: perilla del mock)
    env.hp.hidden_products = {"ipv4-per-gb", "ipv6-per-gb", "isp-rotating",
                              "isp-dedicated", "mobile-proxies", "scraper-api-credits",
                              "isp-unlimited", "ipv6-static", "ipv4-dedicated-old",
                              "residential-premium"}
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.sync_catalog(env.hp)
        await session.commit()
    assert result["ok"]
    async with env.sm() as session:
        products = (await session.execute(select(Product))).scalars().all()
        removed = [p for p in products if p.provider_product_id != "residential-lite"]
        # Lo retirado del listado: sin disponibilidad y marcado retired (la
        # fila NO se borra — el historial conserva sus claves foráneas).
        assert all(p.available is False for p in removed)
        assert all(p.state == "retired" for p in removed)
        assert all(p.id for p in removed)  # filas conservadas
        kept = next(p for p in products if p.provider_product_id == "residential-lite")
        assert kept.available is True
        assert kept.state == "active"
        # v1.4.0: los retirados desaparecen del catálogo administrativo normal
        catalog = env.container.bundle(session).catalog
        page, total, pages = await catalog.admin_catalog_page(0, include_retired=False)
        assert all(p.state != "retired" for p in page)
        page_all, total_all, _ = await catalog.admin_catalog_page(0, include_retired=True)
        assert total_all > total
        assert any(p.state == "retired" for p in page_all)


@pytest.mark.asyncio
async def test_mock_order_idempotency(env):
    """Misma Idempotency-Key → misma orden, un solo cobro."""
    async with env.sm() as session:
        r1 = await env.hp.create_order(product_id="residential-lite", quantity=5,
                                       idempotency_key="ord-test-1")
        r2 = await env.hp.create_order(product_id="residential-lite", quantity=5,
                                       idempotency_key="ord-test-1")
        assert r1.order_id == r2.order_id
        assert env.hp.balance_cents == 50_000 - 200  # un solo cargo (40c/GB × 5)
        with pytest.raises(Exception):
            await env.hp.create_order(product_id="residential-lite", quantity=5000,
                                      idempotency_key="ord-test-2")
        # saldo insuficiente
        env.hp.balance_cents = 0
        from app.integrations.hproxy import InsufficientResellerBalance

        with pytest.raises(InsufficientResellerBalance):
            await env.hp.create_order(product_id="residential-lite", quantity=5,
                                      idempotency_key="ord-test-3")


@pytest.mark.asyncio
async def test_mock_credit_idempotent(env):
    r1 = await env.hp.grant_customer_credit(2500, "pay_1", "tg-1")
    r2 = await env.hp.grant_customer_credit(2500, "pay_1", "tg-1")  # mismo request_id
    assert r2.get("status") == "already_applied"
    assert env.hp._customer_credit["tg-1"] == 2500  # no se duplica
    with pytest.raises(ValueError):
        await env.hp.grant_customer_credit(999_999_00, "pay_2", "tg-1")  # límite $5,000


@pytest.mark.asyncio
async def test_export_csv(env):
    from tests.conftest import make_paid_order, make_user, seed_catalog

    await seed_catalog(env)
    user = await make_user(env, 700)
    await make_paid_order(env, user, quantity=5, enable_live=True)
    async with env.sm() as session:
        from datetime import datetime, timedelta, timezone

        start = datetime.now(timezone.utc) - timedelta(days=1)
        orders_csv = await export_orders_csv(session, start, datetime.now(timezone.utc))
        ledger_csv = await export_ledger_csv(session, start, datetime.now(timezone.utc))
    text = orders_csv.decode()
    assert "total_usd" in text and "number" in text and "status" in text
    assert "completed" in text
    assert "revenue" in ledger_csv.decode()


@pytest.mark.asyncio
async def test_low_balance_alert(env):
    """Alerta cuando el saldo del proveedor queda por debajo del umbral."""
    from app.services.scheduler import Reconciler

    reconciler = Reconciler(env.container)
    env.hp.balance_cents = 500  # < umbral 1000
    report = await reconciler.tick()
    assert report["balance"]["ok"] is True
    assert any("SALDO DEL PROVEEDOR INSUFICIENTE" in m.upper() for m in env.notifier.admin_messages)
    # no vuelve a alertar hasta restaurarse
    env.notifier.admin_messages.clear()
    await reconciler.tick()
    assert not any("SALDO DEL PROVEEDOR" in m.upper() for m in env.notifier.admin_messages)
    # restauración genera aviso de recuperación
    env.hp.balance_cents = 5000
    await reconciler.tick()
    assert any("restaurado" in m.lower() for m in env.notifier.admin_messages)
