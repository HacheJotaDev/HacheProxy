"""Punto de entrada: arranca API (uvicorn), bot de Telegram y conciliador.

- Sin BOT_TOKEN: arranca solo la API (útil para health/IPN en pruebas).
- v1.3.0: SIN simuladores. Si falta una clave o HPROXY_API_MODE no es «live»,
  el arranque se niega: el entorno comercial nunca opera con datos ficticios
  (los mocks viven únicamente en las pruebas automatizadas, tests/conftest.py).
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

from sqlalchemy import select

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


def require_live_integrations(settings) -> None:
    """v1.3.0: el entorno comercial arranca solo con integraciones reales.

    Los simuladores quedan separados por completo de este punto de entrada:
    si HPROXY_API_MODE no es «live» o falta alguna clave, el proceso no
    arranca. Así es imposible vender con catálogo, precios, facturas o saldos
    ficticios como respaldo (los mocks se inyectan solo en las pruebas,
    tests/conftest.py, que construyen su propio contenedor).
    """
    problems = []
    if settings.hproxy_api_mode != "live":
        problems.append("HPROXY_API_MODE debe ser «live» (simuladores eliminados del entorno comercial)")
    if not settings.hproxy_api_key:
        problems.append("falta HPROXY_API_KEY (proveedor)")
    if not settings.nowpayments_api_key:
        problems.append("falta NOWPAYMENTS_API_KEY (pasarela de pago)")
    if problems:
        raise RuntimeError(
            "Arranque cancelado — el entorno comercial exige integraciones reales: "
            + "; ".join(problems)
            + ". Revisa el .env y vuelve a arrancar."
        )


async def live_startup_verification(container: AppContainer) -> None:
    """v1.3.0: arranque mostrando exclusivamente información verificada.

    1. Saldo del proveedor: se invalida el valor heredado (posible resto de
       la era simulada) y se re-verifica contra el proveedor real; si no
       responde, queda «—» hasta el primer ciclo del conciliador.
    2. Catálogo: sincronización forzada contra el proveedor real (solo
       lectura). Todo producto que el proveedor no respalda queda fuera de
       venta YA, sin esperar a la ventana de 12 h del conciliador; los
       productos nuevos siguen llegando deshabilitados (aprobación del
       administrador). Si el proveedor no responde, el menú comercial queda
       vacío antes que ofrecer algo sin verificar (el conciliador lo
       recupera solo en cuanto el proveedor responda).
    """
    async with container.sessionmaker() as session:
        bundle = container.bundle(session)
        await bundle.settings_svc.set("provider_balance_cents", None)
        try:
            balance = await container.hproxy.reseller_balance()
            await bundle.settings_svc.set("provider_balance_cents", balance.balance_cents)
        except Exception as exc:
            logger.critical(
                "Arranque: no se pudo verificar el saldo del proveedor (%s); "
                "se muestra «—» hasta la primera verificación.", exc,
            )
        result = await bundle.catalog.sync_catalog(container.hproxy)
        if result.get("ok"):
            logger.info(
                "Arranque verificado: catálogo real sincronizado (creados %s, "
                "actualizados %s, remotos %s).",
                result.get("created"), result.get("updated"), result.get("remote"),
            )
            # v1.4.0 (BUG-01): el coste de cada producto se VERIFICA contra el
            # price door (GET /price, solo lectura). Sin coste verificado el
            # producto queda «pendiente de verificar» y NO es comercializable
            # (antes: catálogo entero a $0.00).
            costs = await bundle.catalog.verify_costs(container.hproxy)
            logger.info(
                "Arranque: costes verificados contra el price door (verificados %s, "
                "pendientes %s, fallos %s).",
                costs.get("verified"), costs.get("pending"), costs.get("failed"),
            )
        else:
            logger.critical(
                "Arranque: no se pudo verificar el catálogo contra el proveedor "
                "(%s). El menú comercial queda vacío hasta que el proveedor "
                "responda (el conciliador reintenta cada ciclo).",
                result.get("error"),
            )
            from app.db.models import Product

            for row in (await bundle.session.execute(select(Product))).scalars():
                row.available = False
        await session.commit()


async def resolve_ipn_callback_at_startup(settings) -> str:
    """v1.6.9 (modelo BotUlp, bot.py:303-316): garantiza que el servidor IPN y
    el conciliador arranquen SIEMPRE y que la URL de callback quede resuelta
    y visible en el log ANTES de crear la primera factura.

    - PUBLIC_BASE_URL configurado → se usa tal cual (dominio + Nginx).
    - Vacío → detección automática de la IP pública (5 servicios externos +
      socket UDP de reserva); el resultado queda fijado en
      settings.auto_public_ip y la callback se construye como
      http://IP:PUERTO/webhook/nowpayments[/token].
    - Sin dominio ni IP detectable → "" (facturas sin callback; queda la
      recuperación manual del admin, igual que v1.6.8).

    Devuelve la URL final (o "") para el log de arranque.
    """
    from app.config import _detect_public_ip  # detección única, cacheada

    if settings.public_base_url:
        url = settings.ipn_callback_url or ""
        logger.info("IPN callback (PUBLIC_BASE_URL): %s", url or "—")
        return url

    # Detección de red fuera del event loop (urllib síncrono, una sola vez)
    ip = await asyncio.to_thread(_detect_public_ip)
    if ip:
        settings.auto_public_ip = ip
        logger.info(
            "IP pública detectada automáticamente: %s — callback IPN directo "
            "http://%s:%s%s (modelo BotUlp; HTTPS no es requisito oficial del "
            "callback: lo son URL pública, sin autorización y ≤3000 ms)",
            ip, ip, settings.api_port, settings.nowpayments_ipn_path,
        )
    else:
        logger.warning(
            "Sin PUBLIC_BASE_URL ni IP pública detectable: las facturas nacerán "
            "SIN callback IPN (queda la recuperación manual del admin)."
        )
        return ""
    url = settings.ipn_callback_url or ""
    logger.info("IPN callback resuelto al arrancar: %s", url)
    return url


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    logger.info("HacheProxy v%s arrancando (env=%s)", __version__, settings.app_env)
    # v1.3.0: sin simuladores — sin integraciones reales no hay arranque.
    require_live_integrations(settings)
    # v1.6.9 (modelo BotUlp): resolver la URL de callback IPN ANTES de las
    # advertencias de configuración, para que el diagnóstico de arranque
    # (validate_runtime) ya conozca la IP detectada y el binding real del
    # puerto. El servidor IPN (FastAPI) y el conciliador arrancan siempre,
    # como en BotUlp.
    await resolve_ipn_callback_at_startup(settings)
    for problem in settings.validate_runtime():
        logger.warning("Configuración: %s", problem)

    engine = make_engine(settings)
    sessionmaker = make_sessionmaker(engine)
    await ensure_schema(engine, settings)
    async with sessionmaker() as session:
        await SettingsService(session, settings).ensure_defaults()
        await session.commit()

    # ---- Clientes de integración: SOLO reales (v1.3.0) ----
    # Sin clave o sin modo «live» el arranque ya se negó arriba
    # (require_live_integrations): aquí no existe respaldo simulado.
    from app.integrations.hproxy import HProxyClient
    from app.integrations.nowpayments import NowPaymentsClient

    hproxy = HProxyClient(settings.hproxy_api_key, settings.hproxy_api_base_url)
    logger.info("HProxy: cliente REAL (%s)", settings.hproxy_api_base_url)

    # v1.1.1 (ERROR-403): el entorno queda visible en el log; un mismatch
    # clave↔entorno es la causa nº1 de «403 Invalid api key».
    # v1.6.8 (modelo BotUlp): el cliente SOLO lleva la API key — sin email,
    # contraseña ni JWT del panel; la moneda la elige el cliente en la página
    # y el payment_id llega por el IPN firmado.
    np = NowPaymentsClient(settings.nowpayments_api_key, settings.nowpayments_base_url)
    logger.info(
        "NOWPayments: cliente REAL · entorno=%s (%s) · autenticación: solo x-api-key · "
        "moneda: la elige el cliente en la página · descubrimiento: IPN firmado",
        settings.nowpayments_environment, settings.nowpayments_base_url,
    )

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

    # v1.3.0: arranque verificado — saldo y catálogo reales antes de servir:
    # purga restos de la era simulada del menú comercial y del panel.
    await live_startup_verification(container)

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
