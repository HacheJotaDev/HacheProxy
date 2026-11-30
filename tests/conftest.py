"""Fixtures compartidas de pruebas: SQLite temporal, contenedor con mocks."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import build_settings
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.models import Product, User
from app.integrations.hproxy.mock import MockHProxyClient
from app.integrations.nowpayments.mock import MockNowPaymentsClient
from app.services.container import AppContainer
from app.services.crypto import SecretBox
from app.services.notifier import NullNotifier
from app.services.settings_service import SettingsService
from app.services import users as users_service


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    settings = build_settings(
        _env_file=None,
        app_env="development",
        bot_token="",
        admin_ids="999",
        hproxy_api_mode="mock",
        # v1.2.0: despliegue «con dominio» por defecto (facturas alojadas +
        # IPN). Los tests del flujo sin dominio (pago directo) lo anulan.
        public_base_url="https://bot.example.com",
        nowpayments_ipn_path_token="test-path-token",
        nowpayments_ipn_secret="test-ipn-secret",
        markup_percent=100,
        live_orders_enabled=True,
        max_order_amount_cents=50000,
        daily_purchase_limit_cents=100000,
        max_open_orders_per_user=3,
        price_drift_tolerance_percent=0,
    )
    hp = MockHProxyClient(initial_balance_cents=50_000)
    np = MockNowPaymentsClient(ipn_secret="test-ipn-secret", min_amount=2.0)
    notifier = NullNotifier()
    box = SecretBox(None)
    container = AppContainer(
        settings=settings,
        sessionmaker=sessionmaker,
        hproxy=hp,
        np=np,
        notifier=notifier,
        secret_box=box,
    )
    container.stop_event = asyncio.Event()

    async with sessionmaker() as session:
        await SettingsService(session, settings).ensure_defaults()
        await session.commit()

    yield SimpleNamespace(
        container=container,
        sm=sessionmaker,
        engine=engine,
        settings=settings,
        hp=hp,
        np=np,
        notifier=notifier,
    )
    await engine.dispose()


async def seed_catalog(env, *, enabled: bool = True, product_id: str = "residential-lite") -> Product:
    """Sincroniza el catálogo mock y habilita un producto para venta.

    v1.4.0: igual que el arranque real, tras sincronizar se VERIFICAN los
    costes contra el price door (el mock no publica coste en /products, como
    la API real): sin verificación el producto queda «pendiente» y no es
    vendible — exactamente el fallo de los $0.00 en producción.
    """
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.sync_catalog(env.hp)
        assert result["ok"]
        result_costs = await bundle.catalog.verify_costs(env.hp)
        assert result_costs["verified"] >= 1
        product = (
            await session.execute(select(Product).where(Product.provider_product_id == product_id))
        ).scalar_one()
        product.enabled = enabled
        await session.commit()
        return product


async def make_user(env, telegram_id: int = 111, *, role: str = "client") -> User:
    async with env.sm() as session:
        user = await users_service.get_or_create(session, env.settings, telegram_id, username=f"u{telegram_id}")
        if role == "admin":
            user.role = "admin"
        await session.commit()
        return user


async def make_paid_order(env, user: User, *, quantity: int = 5, enable_live: bool = True):
    """Crea un pedido con factura y simula el pago verificado (IPN finished)."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _quote = await bundle.orders.create_order(
            user, product, quantity, terms_version="test"
        )
        payment = await bundle.payments.create_invoice_for_order(order)
        await session.commit()
        invoice_id = payment.invoice_id

    async with env.sm() as s2:
        await SettingsService(s2, env.settings).set("live_orders_enabled", enable_live)
        await s2.commit()

        payload, signature = env.np.build_ipn_payload(invoice_id, "finished")
        async with env.sm() as s3:
            bundle3 = env.container.bundle(s3)
            outcome = await bundle3.payments.handle_ipn(
                __import__("json").dumps(payload).encode(), signature
            )
            await s3.commit()
        return invoice_id, outcome
