"""Supervisión de tareas críticas de larga duración (v1.0.2 — BUG-003).

Por qué existe: en v1.0.0/1.0.1 las tareas se lanzaban con asyncio.create_task()
y nadie observaba su resultado; una excepción dentro de run_bot() (el NameError
del logger en la línea del polling) mataba Telegram en silencio mientras la API
seguía respondiendo /health con status=ok. Además, la referencia a la tarea
permanecía en la lista `tasks`, por lo que asyncio ni siquiera llegaba a
registrar el clásico "Task exception was never retrieved": ni un solo rastro en
los logs del contenedor.

Qué hace esta clase:

1. Registra la excepción con traceback completo (el filtro de secretos de
   app.logging_setup redacta tokens antes de que salga a stdout).
2. Publica el estado del componente en container.component_state para que
   /health informe la verdad por componente (BUG-004).
3. Reintenta tareas reiniciables (bot, reconciler) con backoff exponencial
   1→2→4→8→15→30→60 s en lugar de dejarlas muertas para siempre.
4. Si una tarea crítica no reiniciable (la API) muere, activa stop_event para
   que el proceso se cierre de forma ordenada y Docker lo reinicie entero
   (restart: unless-stopped) en lugar de dejar un contenedor a medias.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from app.logging_setup import get_logger, redact_text
from app.services.container import AppContainer

logger = get_logger("app.supervisor")

# Delays de reintento: el primero es corto (fallos transitorios de red), el
# último limita el martilleo cuando el problema es persistente (p. ej. sin
# conectividad con Telegram durante horas).
DEFAULT_RESTART_DELAYS: tuple[float, ...] = (1, 2, 4, 8, 15, 30, 60)


def set_component(
    container: AppContainer,
    name: str,
    status: str,
    *,
    error: BaseException | str | None = None,
) -> None:
    """Actualiza component_state[name] para que /health refleje la verdad."""
    state = container.component_state.setdefault(name, {})
    state["status"] = status
    state["since"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if error is not None:
        text = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
        state["last_error"] = redact_text(text)[:300]
    elif status == "running":
        # Recuperado: el error anterior ya no representa el estado actual.
        state.pop("last_error", None)


class TaskSupervisor:
    """Lanza y vigila tareas de larga duración; reintenta las reiniciables."""

    def __init__(
        self,
        container: AppContainer,
        stop_event: asyncio.Event,
        *,
        restart_delays: tuple[float, ...] = DEFAULT_RESTART_DELAYS,
    ) -> None:
        self.container = container
        self.stop_event = stop_event
        self.restart_delays = restart_delays
        self._tasks: dict[str, asyncio.Task] = {}

    def spawn(
        self,
        name: str,
        factory: Callable[[], Awaitable[Any]],
        *,
        restart: bool = False,
    ) -> None:
        """Pone en marcha `factory` bajo supervisión bajo el nombre `name`.

        - restart=False (crítico): si falla, se registra la excepción y se
          activa stop_event para cerrar el proceso completo.
        - restart=True (resiliente): se reintenta con backoff mientras el
          proceso no esté parando.
        """
        if name in self._tasks:
            raise RuntimeError(f"Tarea '{name}' ya está bajo supervisión")
        set_component(self.container, name, "starting")
        self._tasks[name] = asyncio.create_task(
            self._runner(name, factory, restart), name=f"supervisor:{name}"
        )
        logger.info("Tarea supervisada iniciada: %s (restart=%s)", name, restart)

    async def _runner(self, name: str, factory: Callable[[], Awaitable[Any]], restart: bool) -> None:
        attempt = 0
        while not self.stop_event.is_set():
            try:
                await factory()
            except asyncio.CancelledError:
                set_component(self.container, name, "stopped")
                raise  # cierre ordenado: propagamos la cancelación
            except Exception as exc:  # noqa: BLE001 — supervisamos TODO fallo
                attempt += 1
                set_component(self.container, name, "failed", error=exc)
                logger.error(
                    "Tarea crítica '%s' falló (intento %d): %s", name, attempt, exc,
                    exc_info=True,
                )
                if not restart:
                    logger.error(
                        "La tarea '%s' no es reiniciable: se solicita la parada "
                        "ordenada del contenedor para reinicio completo", name,
                    )
                    self.stop_event.set()
                    return
                delay = self.restart_delays[min(attempt - 1, len(self.restart_delays) - 1)]
                set_component(self.container, name, "restarting", error=exc)
                self.container.component_state[name]["restarts"] = attempt
                logger.warning("Tarea '%s' se reiniciará en %s s", name, delay)
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=delay)
                except TimeoutError:
                    set_component(self.container, name, "starting")
                    continue
                # stop_event activado durante la espera: cierre ordenado.
                set_component(self.container, name, "stopped")
                return
            else:
                # Terminó sin excepción (p. ej. bot deshabilitado por falta de
                # token). Respetamos estados terminales que la propia tarea
                # haya fijado (como "disabled").
                current = self.container.component_state.get(name, {}).get("status")
                if current not in ("disabled",):
                    set_component(self.container, name, "stopped")
                logger.info("Tarea '%s' terminó de forma ordenada", name)
                return

    async def shutdown(self) -> None:
        """Cancela todas las tareas supervisadas y espera su cierre."""
        for task in self._tasks.values():
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        for name in self._tasks:
            set_component(self.container, name, "stopped")
        self._tasks.clear()

    def status(self, name: str) -> dict:
        return self.container.component_state.get(name, {})
