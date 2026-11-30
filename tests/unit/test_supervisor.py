"""Pruebas de TaskSupervisor (v1.0.2, BUG-003).

Cubre el requisito de validación: "Simular excepciones de las tareas asíncronas".
Regresión del fallo real de la VPS: una excepción en run_bot() dejaba Telegram
muerto en silencio porque nadie observaba las tareas de asyncio.create_task().
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from app.services.container import AppContainer
from app.services.supervisor import DEFAULT_RESTART_DELAYS, TaskSupervisor, set_component


def make_container() -> AppContainer:
    return AppContainer(
        settings=None, sessionmaker=None, hproxy=None, np=None
    )


async def wait_until(predicate, timeout: float = 3.0):
    """Espera activa acotada para estados del supervisor (tests rápidos)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return False


async def test_excepcion_se_registra_y_se_reinicia_con_backoff():
    container = make_container()
    stop = asyncio.Event()
    sup = TaskSupervisor(container, stop, restart_delays=(0.05, 0.1))

    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom-simulado")
        await asyncio.Event().wait()  # segunda vida: corre hasta shutdown

    sup.spawn("bot", factory, restart=True)
    assert await wait_until(lambda: calls["n"] >= 2), "la tarea no se reinició"

    state = container.component_state["bot"]
    assert state["status"] == "running" or state["status"] == "starting"
    assert "boom-simulado" in (state.get("last_error") or "")
    assert container.component_state["bot"]["restarts"] == 1 or calls["n"] == 2

    await sup.shutdown()
    assert container.component_state["bot"]["status"] == "stopped"
    assert stop.is_set() is False  # el reinicio no debe parar el proceso


async def test_excepcion_en_tarea_critica_activa_stop_event(caplog):
    container = make_container()
    stop = asyncio.Event()
    sup = TaskSupervisor(container, stop)

    async def factory():
        raise RuntimeError("api-fatal")

    caplog.set_level(logging.ERROR)
    sup.spawn("api", factory, restart=False)
    assert await wait_until(lambda: stop.is_set()), "stop_event no se activó ante fallo crítico"
    assert container.component_state["api"]["status"] == "failed"
    assert "api-fatal" in (container.component_state["api"].get("last_error") or "")
    assert any("api-fatal" in r.message for r in caplog.records), "la excepción no quedó en logs"


async def test_tarea_que_termina_sin_excepcion_queda_stopped():
    container = make_container()
    stop = asyncio.Event()
    sup = TaskSupervisor(container, stop)

    async def factory():
        return "fin"

    sup.spawn("reconciler", factory, restart=True)
    assert await wait_until(
        lambda: container.component_state["reconciler"]["status"] == "stopped"
    ), "una tarea que termina de forma ordenada debe quedar 'stopped'"


async def test_tarea_deshabilitada_reserva_su_estado():
    container = make_container()
    stop = asyncio.Event()
    sup = TaskSupervisor(container, stop)

    async def factory():
        set_component(container, "bot", "disabled")  # como run_bot sin token

    sup.spawn("bot", factory, restart=True)
    assert await wait_until(
        lambda: container.component_state["bot"]["status"] == "disabled"
    ), "el estado 'disabled' fijado por la propia tarea debe respetarse"


async def test_shutdown_cancela_tareas_vivas():
    container = make_container()
    stop = asyncio.Event()
    sup = TaskSupervisor(container, stop)

    async def factory():
        await asyncio.Event().wait()  # vive hasta cancelación

    sup.spawn("bot", factory, restart=True)
    st = sup.status("bot")
    assert st["status"] in ("starting", "running")
    await sup.shutdown()
    assert container.component_state["bot"]["status"] == "stopped"


async def test_set_component_redacta_secretos_en_last_error():
    container = make_container()
    set_component(
        container, "bot", "failed",
        error=RuntimeError("fallo con token 1234567890:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQrrSStt en la URL"),
    )
    leaked = container.component_state["bot"]["last_error"]
    assert "1234567890:" not in leaked
    assert "***" in leaked


async def test_no_permite_duplicar_nombre_de_tarea():
    container = make_container()
    stop = asyncio.Event()
    sup = TaskSupervisor(container, stop)

    async def factory():
        await asyncio.Event().wait()

    sup.spawn("bot", factory)
    with pytest.raises(RuntimeError):
        sup.spawn("bot", factory)
    await sup.shutdown()


async def test_backoff_respeta_delays_por_defecto():
    container = make_container()
    stop = asyncio.Event()
    sup = TaskSupervisor(container, stop, restart_delays=DEFAULT_RESTART_DELAYS)
    assert sup.restart_delays[0] == 1 and sup.restart_delays[-1] == 60


def test_json_formatter_redacta_tokens_en_tracebacks():
    """El campo exc del JSON de logs no debe filtrar tokens (BUG-003, requisito)."""
    import logging
    import sys

    from app.logging_setup import JsonFormatter

    token = "1234567890:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQrrSStt"
    try:
        raise RuntimeError(f"fallo al llamar a Telegram con {token}")
    except RuntimeError:
        rec = logging.LogRecord(
            "app.main", logging.ERROR, "f.py", 1, "tarea falló", (), sys.exc_info()
        )
    out = JsonFormatter().format(rec)
    assert "1234567890:" not in out and "AAbbCCddEEffGGhh" not in out
    assert "***" in out
