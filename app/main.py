"""Punto de entrada: arranca API (uvicorn), bot de Telegram y conciliador.

- Sin BOT_TOKEN: arranca solo la API (útil para health/IPN en pruebas).
- Clientes en modo mock cuando falten claves API (documentado; no es una
  integración real funcionando).
- Un solo proceso y un solo motor de DB: consumo mínimo para VPS de 1-2 GB.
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


async def run_bot(container: AppContainer) -> None:
    settings = container.settings
    if not settings.bot_token:
        logger.warning("BOT_TOKEN vacío: el bot de Telegram queda deshabilitado (solo API)")
        return
    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.fsm.storage.memory import MemoryStorage

    from app.bot.handlers import build_routers
    from app.bot.middlewares import DbSessionMiddleware, RateLimitMiddleware, UserContextMiddleware

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(DbSessionMiddleware(container))
    dp.update.middleware(UserContextMiddleware())
    dp.update.outer_middleware(RateLimitMiddleware(settings.rate_limit_per_minute))
    dp.include_router(build_routers())

    if settings.bot_webhook_enabled and settings.telegram_webhook_url:
        await bot.set_webhook(
            settings.telegram_webhook_url,
            secret_token=settings.bot_webhook_secret or None,
            drop_pending_updates=True,
        )
        container.bot = bot
        container.dp = dp
        logger.info("Bot en modo webhook: %s", settings.telegram_webhook_url)
        while not container.stop_event.is_set():
            await asyncio.sleep(1)
        await bot.delete_webhook()
    else:
        logger.info("Bot en modo long polling")
        await dp.start_polling(bot, handle_signals=False)


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    logger = get_logger("app.main")
    logger.info("HJ Proxy Store v%s arrancando (env=%s)", __version__, settings.app_env)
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
        logger.info("NOWPayments: cliente REAL (sandbox=%s)", settings.nowpayments_sandbox)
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

    tasks = [
        asyncio.create_task(server.serve(), name="api"),
        asyncio.create_task(reconciler.run_forever(), name="reconciler"),
        asyncio.create_task(run_bot(container), name="bot"),
    ]
    await container.stop_event.wait()
    logger.info("Señal de parada recibida; cerrando…")
    reconciler.stop()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await engine.dispose()
    logger.info("Cierre completado")


if __name__ == "__main__":
    asyncio.run(main())
