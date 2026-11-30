"""Pruebas del health check por componente (v1.0.2, BUG-004).

Requisito de validación: "Verificar el comportamiento del health check ante
fallos". Regresión: en v1.0.0/1.0.1 /health informaba status=ok aunque Telegram
estuviera muerto (BUG-003 real en producción).
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.main import build_api


class BrokenSessionMaker:
    """Sustituto de sessionmaker que simula una base de datos caída."""

    def __call__(self):
        raise RuntimeError("db-down-simulado")

    def __enter__(self):
        raise RuntimeError("db-down-simulado")

    def __exit__(self, *args):
        return False


async def _get_health(container):
    app = build_api(container)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/health")


async def test_todo_operativo(env):
    # En producción el supervisor deja "starting" desde el spawn y el
    # reconciliador pasa a "running" tras su primer ciclo.
    env.container.component_state["reconciler"] = {
        "status": "running", "since": "2026-11-30T00:00:00+00:00",
    }
    r = await _get_health(env.container)
    data = r.json()
    assert r.status_code == 200
    assert data["status"] == "ok"
    assert data["components"]["api"] == "ok"
    assert data["components"]["database"] == "ok"
    assert data["components"]["telegram"] == "disabled"  # sin token en el env de pruebas
    assert data["components"]["reconciler"] in ("starting", "running")


async def test_telegram_configurado_y_caido_reporta_degraded(env):
    # Token presente pero la tarea del bot murió (como en la VPS con BUG-003)
    env.settings.bot_token = "123456789:AAFakeTokenForHealthTest0000000000"
    env.container.component_state["bot"] = {
        "status": "failed",
        "since": "2026-11-30T00:00:00+00:00",
        "last_error": "RuntimeError: name 'logger' is not defined",
    }
    r = await _get_health(env.container)
    data = r.json()
    assert r.status_code == 200  # no 503: la API y la DB siguen vivas
    assert data["status"] == "degraded"
    assert data["components"]["telegram"] == "failed"
    assert "logger" in (data.get("telegram_last_error") or "")


async def test_telegram_reiniciando_tambien_degrada(env):
    env.settings.bot_token = "123456789:AAFakeTokenForHealthTest0000000000"
    env.container.component_state["bot"] = {
        "status": "restarting",
        "since": "2026-11-30T00:00:00+00:00",
        "last_error": "TimeoutError: get_me",
    }
    r = await _get_health(env.container)
    data = r.json()
    assert data["status"] == "degraded"
    assert data["components"]["telegram"] == "restarting"


async def test_telegram_running_da_status_ok(env):
    env.settings.bot_token = "123456789:AAFakeTokenForHealthTest0000000000"
    env.container.component_state["bot"] = {
        "status": "running", "since": "2026-11-30T00:00:00+00:00",
    }
    env.container.component_state["reconciler"] = {
        "status": "running", "since": "2026-11-30T00:00:00+00:00",
    }
    r = await _get_health(env.container)
    data = r.json()
    assert data["status"] == "ok"
    assert data["components"]["telegram"] == "running"
    assert data["components"]["reconciler"] == "running"


async def test_conciliador_caido_degrada(env):
    env.container.component_state["reconciler"] = {
        "status": "failed",
        "since": "2026-11-30T00:00:00+00:00",
        "last_error": "RuntimeError: reconciler-down",
    }
    r = await _get_health(env.container)
    data = r.json()
    assert data["status"] == "degraded"
    assert data["components"]["reconciler"] == "failed"
    assert "reconciler-down" in (data.get("reconciler_last_error") or "")


async def test_base_de_datos_caida_responde_503(env):
    env.container.sessionmaker = BrokenSessionMaker()
    r = await _get_health(env.container)
    data = r.json()
    assert r.status_code == 503
    assert data["status"] == "degraded"
    assert data["components"]["database"] == "error"


async def test_estado_desconocido_no_se_reporta_operativo(env):
    # Sin supervisor detrás (estado "unknown"): nunca "ok" (BUG-004)
    env.settings.bot_token = "123456789:AAFakeTokenForHealthTest0000000000"
    env.container.component_state["bot"] = {"status": "unknown"}
    r = await _get_health(env.container)
    data = r.json()
    assert data["status"] == "degraded"
    assert data["components"]["telegram"] == "failed"


async def test_last_error_no_expone_token(env):
    env.settings.bot_token = "123456789:AAFakeTokenForHealthTest0000000000"
    env.container.component_state["bot"] = {
        "status": "failed",
        "since": "x",
        "last_error": "Fallo al usar 123456789:AAFakeTokenForHealthTest0000000000",
    }
    r = await _get_health(env.container)
    body = r.text
    assert "AAFakeTokenForHealthTest" not in body
    assert "***" in body
