"""Regresiones v1.3.1: la tienda no cobra lo que no puede respaldar.

- Gate comercial apagado (LIVE_ORDERS_ENABLED=false): no se acepta ningún
  pago real — el servicio rechaza la factura aunque se le llame directo.
- Saldo del proveedor insuficiente o no verificable: sin factura, con
  auditoría del bloqueo y una única alerta al admin (deduplicada).
- Con saldo suficiente (>= costo cotizado) la factura se emite con normalidad.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, Order, Payment
from app.integrations.hproxy import HProxyError
from app.services.payments import PaymentsDisabledError, ProviderBalanceError
from app.services.settings_service import SettingsService
from tests.conftest import make_user, seed_catalog


async def _order_ready(env, user) -> Order:
    """Pedido awaiting_payment listo para facturar (gate activo)."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        product = await bundle.catalog.get_by_provider_id("residential-lite")
        order, _quote = await bundle.orders.create_order(user, product, 5, terms_version="t")
        await session.commit()
        return order


async def _order_again(env, user, order_id: int) -> Order:
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        return await bundle.orders.get_for_user(user.id, order_id)


async def _payments_of(env, order_id: int) -> list:
    async with env.sm() as session:
        rows = (
            await session.execute(select(Payment).where(Payment.order_id == order_id))
        ).scalars()
        return list(rows)


async def test_gate_desactivado_no_se_acepta_ningun_pago(env):
    """LIVE_ORDERS_ENABLED=false → el servicio rechaza toda factura.

    Se puede consultar catálogo y crear pedidos, pero ningún pago real se
    acepta (defensa en profundidad, aunque la UI ya bloquee el checkout).
    """
    await seed_catalog(env)
    user = await make_user(env, 111)
    async with env.sm() as session:
        await SettingsService(session, env.settings).set("live_orders_enabled", False)
        await session.commit()

    order = await _order_ready(env, user)  # crear pedido sigue siendo posible
    env.notifier.admin_messages.clear()

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        with pytest.raises(PaymentsDisabledError):
            await bundle.payments.create_invoice_for_order(order)
        await session.commit()

    assert await _payments_of(env, order.id) == []  # sin factura, sin cobro


async def test_saldo_insuficiente_no_se_genera_factura(env, monkeypatch):
    """Saldo verificado < costo cotizado → sin factura, con auditoría.

    La alerta al admin se emite una sola vez (deduplicada por intento).
    """
    await seed_catalog(env)
    user = await make_user(env, 111)
    order = await _order_ready(env, user)
    low = order.cost_quote_cents - 1

    async def _low():
        return SimpleNamespace(balance_cents=low)

    monkeypatch.setattr(env.container.hproxy, "reseller_balance", _low)

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order2 = await bundle.orders.get_for_user(user.id, order.id)
        with pytest.raises(ProviderBalanceError):
            await bundle.payments.create_invoice_for_order(order2)
        # Segundo intento: misma denegación, sin duplicar la alerta.
        with pytest.raises(ProviderBalanceError):
            await bundle.payments.create_invoice_for_order(order2)
        await session.commit()

    assert await _payments_of(env, order.id) == []
    blocked = [a for a in env.notifier.admin_messages if "VENTA BLOQUEADA" in a]
    assert len(blocked) == 1
    async with env.sm() as session:
        actions = [
            a.action
            for a in (await session.execute(select(AuditLog))).scalars()
        ]
        assert actions.count("payment.blocked_provider_balance") == 2
        # La caché del panel refleja el saldo VERIFICADO, no el heredado.
        assert await SettingsService(session, env.settings).get_provider_balance_cents() == low


async def test_saldo_no_verificable_no_se_genera_factura(env, monkeypatch):
    """Proveedor sin responder al facturar → sin factura (no se cobra a ciegas)."""
    await seed_catalog(env)
    user = await make_user(env, 111)
    order = await _order_ready(env, user)

    async def _boom():
        raise HProxyError("proveedor caído")

    monkeypatch.setattr(env.container.hproxy, "reseller_balance", _boom)

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order2 = await bundle.orders.get_for_user(user.id, order.id)
        with pytest.raises(ProviderBalanceError):
            await bundle.payments.create_invoice_for_order(order2)
        await session.commit()

    assert await _payments_of(env, order.id) == []


async def test_saldo_suficiente_emite_factura_con_normalidad(env, monkeypatch):
    """Límite exacto: saldo == costo cotizado → la factura se emite."""
    await seed_catalog(env)
    user = await make_user(env, 111)
    order = await _order_ready(env, user)

    async def _exact():
        return SimpleNamespace(balance_cents=order.cost_quote_cents)

    monkeypatch.setattr(env.container.hproxy, "reseller_balance", _exact)

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order2 = await bundle.orders.get_for_user(user.id, order.id)
        payment = await bundle.payments.create_invoice_for_order(order2)
        await session.commit()
        assert payment.invoice_id

    assert len(await _payments_of(env, order.id)) == 1
