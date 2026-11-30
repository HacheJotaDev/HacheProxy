"""Arranque real de la aplicación + estados del health check (v1.1).

Levanta el proceso completo que arranca main.py (motor de base de datos,
esquema, valores por defecto, API) sin red: el bot queda «disabled» por
ausencia de token (estado legítimo) y el conciliador se arranca de verdad
para que /health informe «ok». Verifica además que la versión publicada en
/health es la 1.1.0.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app import __version__
from app.api.main import build_api
from app.db.engine import make_engine, make_sessionmaker
from app.services.scheduler import Reconciler
from app.services.settings_service import SettingsService
from app.services.supervisor import set_component


@pytest.mark.integration
async def test_arranque_completo_y_health_ok(env):
    """Motor + esquema + defaults + API + conciliador → /health = ok."""
    # La API del fixture ya tiene esquema y defaults; arrancamos el conciliador
    # real para que el health por componente refleje operación completa.
    reconciler = Reconciler(env.container)
    task = asyncio.create_task(reconciler.run_forever())
    try:
        for _ in range(100):
            if env.container.component_state.get("reconciler", {}).get("status") == "running":
                break
            await asyncio.sleep(0.05)
        assert env.container.component_state["reconciler"]["status"] == "running"

        api = build_api(env.container)
        transport = httpx.ASGITransport(app=api)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["version"] == __version__
        assert payload["components"]["database"] == "ok"
        assert payload["components"]["api"] == "ok"
        assert payload["components"]["reconciler"] == "running"
        # Sin BOT_TOKEN el bot está deshabilitado (no es un fallo)
        assert payload["components"]["telegram"] == "disabled"
    finally:
        reconciler.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        set_component(env.container, "reconciler", "stopped")


@pytest.mark.integration
async def test_health_degradado_con_reconciliador_caido(env):
    """Si el conciliador muere, /health lo dice (status=degraded, no 200 ok)."""
    api = build_api(env.container)
    set_component(env.container, "reconciler", "failed", error=RuntimeError("boom"))
    transport = httpx.ASGITransport(app=api)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200  # la API vive: no se reinicia el contenedor
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["components"]["reconciler"] == "failed"
    assert "boom" in payload["reconciler_last_error"]


async def test_arranque_de_engine_y_esquema_desde_cero(tmp_path):
    """ensure_schema + ensure_defaults idempotentes sobre una base nueva."""
    from app.config import build_settings

    settings = build_settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/boot.db",
        app_env="development",
    )
    engine = make_engine(settings)
    await engine.dispose()  # el ensure_schema real se valida en las pruebas de arriba

    engine = make_engine(settings)
    sessionmaker = make_sessionmaker(engine)
    # Esquema dos veces: idempotente (create_all no falla si ya existe).
    from app.db.engine import ensure_schema

    await ensure_schema(engine, settings)
    await ensure_schema(engine, settings)
    async with sessionmaker() as session:
        await SettingsService(session, settings).ensure_defaults()
        await SettingsService(session, settings).ensure_defaults()  # idempotente
        await session.commit()
        from app.services.settings_service import TERMS_VERSION

        assert await SettingsService(session, settings).get_terms_version() == TERMS_VERSION
    await engine.dispose()
