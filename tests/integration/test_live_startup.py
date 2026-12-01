"""Regresiones v1.3.0: separación total de simuladores y arranque verificado.

- main() se niega a arrancar sin integraciones reales (modo live + claves):
  el entorno comercial no puede operar con datos ficticios de respaldo.
- La verificación de arranque en vivo (live_startup_verification) purga el
  menú comercial: todo producto que el proveedor real no respalda queda
  fuera de venta YA (sin esperar la ventana de 12 h del conciliador) y el
  saldo heredado de la era simulada se re-verifica contra el proveedor real.
- Si el proveedor no responde al arrancar, el menú comercial queda vacío
  antes que ofrecer algo sin verificar; el saldo muestra «—» (None).
"""

from __future__ import annotations

import pytest

from app.config import build_settings
from app.integrations.hproxy import HProxyError
from app.integrations.hproxy.mock import MockHProxyClient
from app.services.settings_service import SettingsService
from tests.conftest import seed_catalog


def _settings(**kw) -> object:
    base = dict(
        bot_token="",
        admin_ids="999",
        hproxy_api_mode="live",
        hproxy_api_key="hk",
        nowpayments_api_key="nk",
    )
    base.update(kw)
    return build_settings(_env_file=None, **base)


# --------------------------------------------------------------- arranque

def test_arranque_se_niega_con_proveedor_simulado():
    """HPROXY_API_MODE=mock: no hay arranque, no hay menú comercial ficticio."""
    from app.main import require_live_integrations

    with pytest.raises(RuntimeError, match="HPROXY_API_MODE"):
        require_live_integrations(_settings(hproxy_api_mode="mock"))


def test_arranque_se_niega_sin_claves():
    """Sin clave de proveedor o de pasarela: no hay arranque comercial."""
    from app.main import require_live_integrations

    with pytest.raises(RuntimeError, match="HPROXY_API_KEY"):
        require_live_integrations(_settings(hproxy_api_key=""))
    with pytest.raises(RuntimeError, match="NOWPAYMENTS_API_KEY"):
        require_live_integrations(_settings(nowpayments_api_key=""))


def test_arranque_permitido_con_integraciones_reales():
    """Modo live con ambas claves: el arranque procede."""
    from app.main import require_live_integrations

    require_live_integrations(_settings())


# ------------------------------------------- arranque verificado en vivo

async def test_arranque_verificado_purga_menu_y_re_verifica_saldo(env, monkeypatch):
    """Lo que el proveedor real no respalda queda fuera de venta YA.

    El saldo heredado (resto ficticio de la era simulada) se re-verifica
    contra el proveedor: nunca se muestra sin verificar.
    """
    await seed_catalog(env)
    async with env.sm() as session:
        await SettingsService(session, env.settings).set("provider_balance_cents", 12345)
        await session.commit()

    # El «proveedor real» ya no lista el producto de la era demo.
    async def _empty(self):
        return []

    monkeypatch.setattr(MockHProxyClient, "list_products", _empty)

    from app.main import live_startup_verification

    await live_startup_verification(env.container)

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert await bundle.catalog.list_sellable() == []  # fuera de venta YA
        assert await bundle.settings_svc.get_provider_balance_cents() == 50_000  # re-verificado


async def test_arranque_con_proveedor_caido_menu_vacio_y_saldo_sin_verificar(env, monkeypatch):
    """Proveedor caído al arrancar: menú comercial vacío y saldo «—».

    Antes que mostrar datos sin verificar, no se muestra nada; el conciliador
    lo recupera solo cuando el proveedor responda (los productos siguen
    existiendo, solo quedan fuera de venta).
    """
    await seed_catalog(env)
    async with env.sm() as session:
        await SettingsService(session, env.settings).set("provider_balance_cents", 12345)
        await session.commit()

    async def _boom(*args, **kwargs):
        raise HProxyError("proveedor caído")

    monkeypatch.setattr(MockHProxyClient, "list_products", _boom)
    monkeypatch.setattr(MockHProxyClient, "reseller_balance", _boom)

    from app.main import live_startup_verification

    await live_startup_verification(env.container)

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert await bundle.catalog.list_sellable() == []
        assert await bundle.settings_svc.get_provider_balance_cents() is None
