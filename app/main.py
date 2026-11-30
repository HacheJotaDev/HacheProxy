"""Punto de entrada: arranca API (uvicorn), bot de Telegram y conciliador.

- Sin BOT_TOKEN: arranca solo la API (útil para health/IPN en pruebas).
- Clientes en modo mock cuando falten claves API (documentado; no es una
  integración real funcionando).
- Un solo proceso y un solo motor de DB: consumo mínimo para VPS de 1-2 GB.

v1.0.2 (BUG-003): las tres tareas de larga duración (api, reconciler, bot)
pasan por TaskSupervisor. En v1.0.0/1.0.1 una excepción dentro de run_bot()
( allí había un NameError: `logger` no estaba definido en ese ámbito) mataba
Telegram en silencio mientras la API seguía saludable. Ahora toda excepción se
registra con traceback, el estado por componente llega a /health y el bot se
reinicia con backoff exponencial.
"""

from __future__ import annotations

import asyncio
import signal

from app import __version__
from app.api.main import build_api
from app.config import get_settings
from app.db.engine import ensure_schema, make_engine, make_sessionmaker
from app.logging_setup import get_logger, setup_logging
from app.services.container import AppContainer
from app.services.crypto import SecretBox
from app.services.notifier import NullNotifier, TelegramNotifier
from app.services.scheduler import Reconciler
from app.services.settings_service import SettingsService
from app.services.supervisor import TaskSupervisor, set_component

logger = get_logger("app.main")

# Timeout de las primeras llamadas reales a la API de Telegram (get_me,
# set_webhook): evita que un contenedor sin salida a api.telegram.org quede
# eternamente "starting" sin que nadie se entere.
TG_BOOT_TIMEOUT = 15


def build_bot(container: AppContainer):
    """Construye Bot + Dispatcher con middlewares y routers registrados.

    Separado de run_bot() para poder verificar el cableado en pruebas sin
    necesidad de red. Puede lanzar ImportError/TokenValidationError/etc.;
    el supervisor los registra y reintenta.
    """
    settings = container.settings
    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.fsm.storage.memory import MemoryStorage

    from app.bot.handlers import build_routers
    from app.bot.middlewares import (
        BusyGuardMiddleware,
        DbSessionMiddleware,
        RateLimitMiddleware,
        UserContextMiddleware,
    )

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(DbSessionMiddleware(container))
    dp.update.middleware(UserContextMiddleware())
    dp.update.outer_middleware(RateLimitMiddleware(settings.rate_limit_per_minute))
    dp.update.outer_middleware(BusyGuardMiddleware())
    dp.include_router(build_routers(container.notifier))
    return bot, dp


async def run_bot(container: AppContainer) -> None:
    """Ciclo de vida del bot (tarea supervisada; cualquier excepción se reintenta)."""
    settings = container.settings
    if not settings.bot_token:
        logger.warning("BOT_TOKEN vacío: el bot de Telegram queda deshabilitado (solo API)")
        set_component(container, "bot", "disabled")
        return

    set_component(container, "bot", "starting")
    bot, dp = build_bot(container)
    container.bot = bot
    container.dp = dp

    try:
        if settings.bot_webhook_enabled and settings.telegram_webhook_url:
            await asyncio.wait_for(
                bot.set_webhook(
                    settings.telegram_webhook_url,
                    secret_token=settings.bot_webhook_secret or None,
                    drop_pending_updates=True,
                ),
                timeout=TG_BOOT_TIMEOUT,
            )
            set_component(container, "bot", "running")
            logger.info("Bot en modo webhook: %s", settings.telegram_webhook_url)
            while not container.stop_event.is_set():
                await asyncio.sleep(1)
            await bot.delete_webhook()
        else:
            # Verificación REAL contra Telegram antes de prometer polling: un
            # fallo aquí (token inválido, sin salida a Internet) se registra y
            # el supervisor reintenta con backoff en lugar de morir en silencio.
            me = await asyncio.wait_for(bot.get_me(), timeout=TG_BOOT_TIMEOUT)
            set_component(container, "bot", "running")
            logger.info("Bot autenticado como @%s (id=%s)", me.username, me.id)
            logger.info("Bot en modo long polling")
            await dp.start_polling(bot, handle_signals=False)
    finally:
        # start_polling cierra la sesión por defecto, pero si fallamos antes
        # (get_me/set_webhook) o nos cancelan a mitad de petición, la cerramos
        # aquí. AiohttpSession.close() es idempotente.
        await bot.session.close()


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    logger.info("HacheProxy v%s arrancando (env=%s)", __version__, settings.app_env)
    for problem in settings.validate_runtime():
        logger.warning("Configuración: %s", problem)

    engine = make_engine(settings)
    sessionmaker = make_sessionmaker(engine)
    await ensure_schema(engine, settings)
    async with sessionmaker() as session:
        await SettingsService(session, settings).ensure_defaults()
        await session.commit()

    # ---- Clientes de integración (mock si faltan claves) ----
    from app.integrations.hproxy import HProxyClient, MockHProxyClient
    from app.integrations.nowpayments import MockNowPaymentsClient, NowPaymentsClient

    if settings.hproxy_api_mode == "live" and settings.hproxy_api_key:
        hproxy = HProxyClient(settings.hproxy_api_key, settings.hproxy_api_base_url)
        logger.info("HProxy: cliente REAL (%s)", settings.hproxy_api_base_url)
    else:
        hproxy = MockHProxyClient()
        logger.warning("HProxy: MODO MOCK (datos simulados, sin dinero real)")

    if settings.nowpayments_api_key:
        np = NowPaymentsClient(settings.nowpayments_api_key, settings.nowpayments_base_url)
        # v1.1.1 (ERROR-403): el entorno queda visible en el log; un mismatch
        # clave↔entorno es la causa nº1 de «403 Invalid api key».
        logger.info(
            "NOWPayments: cliente REAL · entorno=%s (%s)",
            settings.nowpayments_environment, settings.nowpayments_base_url,
        )
    else:
        np = MockNowPaymentsClient()
        logger.warning("NOWPayments: MODO MOCK (facturas simuladas)")

    # ---- Notificador ----
    notifier: NullNotifier | TelegramNotifier = NullNotifier()
    if settings.bot_token and settings.admin_id_list:
        from aiogram import Bot

        notifier = TelegramNotifier(Bot(settings.bot_token), settings.admin_id_list)

    container = AppContainer(
        settings=settings,
        sessionmaker=sessionmaker,
        hproxy=hproxy,
        np=np,
        notifier=notifier,
        secret_box=SecretBox(settings.data_encryption_key or None),
    )
    container.stop_event = asyncio.Event()

    api = build_api(container)

    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(api, host=settings.api_host, port=settings.api_port,
                       log_level="warning", access_log=False)
    )
    server.install_signal_handlers = lambda: None  # manejamos señales aquí

    reconciler = Reconciler(container)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, container.stop_event.set)
        except NotImplementedError:  # pragma: no cover (Windows dev)
            pass

    async def api_runner():
        # uvicorn.serve() solo retorna si lo cancelan o si uvicorn decide
        # terminar por su cuenta; en ese último caso cerramos todo el proceso.
        await server.serve()
        container.stop_event.set()

    supervisor = TaskSupervisor(container, container.stop_event)
    supervisor.spawn("api", api_runner)                      # crítico: sin reintento
    supervisor.spawn("reconciler", reconciler.run_forever, restart=True)
    supervisor.spawn("bot", lambda: run_bot(container), restart=True)

    await container.stop_event.wait()
    logger.info("Señal de parada recibida; cerrando…")
    reconciler.stop()
    await supervisor.shutdown()
    await engine.dispose()
    logger.info("Cierre completado")


if __name__ == "__main__":
    asyncio.run(main())
