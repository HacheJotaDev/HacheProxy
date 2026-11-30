"""API HTTP (FastAPI): /health, webhook IPN de NOWPayments y webhook de Telegram.

Protección del IPN:
1. Token aleatorio opcional en la ruta (NOWPAYMENTS_IPN_PATH_TOKEN).
2. Firma HMAC-SHA512 oficial verificada contra NOWPAYMENTS_IPN_SECRET.
3. Deduplicación por hash del cuerpo en webhook_events.
Sin IPN secret configurado el endpoint responde 503: nunca se aceptan callbacks
sin poder verificarlos.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import __version__
from app.logging_setup import get_logger, redact_text
from app.services.container import AppContainer

logger = get_logger(__name__)

# Estados internos de un componente que significan "hay un problema ahora".
_BAD_COMPONENT_STATES = frozenset({"failed", "restarting", "error", "unknown"})


def _component_status(container: AppContainer, name: str, *, enabled: bool = True) -> str:
    """Traduce component_state[name] al vocabulario público de /health.

    - disabled: el componente no está configurado (p. ej. sin BOT_TOKEN).
    - running / starting / restarting / failed.
    El estado "unknown" (sin supervisor detrás) se trata como fallo: nunca
    reportamos operativo algo que no podemos verificar (BUG-004).
    """
    if not enabled:
        return "disabled"
    status = (container.component_state.get(name) or {}).get("status", "unknown")
    if status == "running":
        return "running"
    if status in ("starting",):
        return "starting"
    if status in ("restarting",):
        return "restarting"
    return "failed"


def _last_error(container: AppContainer, name: str) -> str | None:
    err = (container.component_state.get(name) or {}).get("last_error")
    if not err:
        return None
    return redact_text(err)[:200]


def build_api(container: AppContainer) -> FastAPI:
    settings = container.settings
    app = FastAPI(title="HJ Proxy Store", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health():
        components: dict[str, str] = {"api": "ok"}  # este endpoint responde: la API vive

        # --- Base de datos ---
        try:
            async with container.sessionmaker() as session:
                from sqlalchemy import text

                await session.execute(text("SELECT 1"))
            db_ok = True
            components["database"] = "ok"
        except Exception as exc:
            logger.warning("Health check DB falló: %s", exc)
            db_ok = False
            components["database"] = "error"

        # --- Telegram (v1.0.2, BUG-004) ---
        # "disabled": sin BOT_TOKEN. "starting": en arranque. "running": el bot
        # se autenticó contra Telegram y está en polling/webhook activo.
        # "restarting"/"failed": la tarea murió (supervisor reintenta o ya no).
        telegram_status = _component_status(
            container, "bot", enabled=bool(settings.bot_token)
        )
        components["telegram"] = telegram_status

        # --- Conciliador ---
        reconciler_status = _component_status(container, "reconciler")
        components["reconciler"] = reconciler_status

        degraded = (
            not db_ok
            or telegram_status in _BAD_COMPONENT_STATES
            or reconciler_status in _BAD_COMPONENT_STATES
        )
        payload: dict = {
            "status": "degraded" if degraded else "ok",
            "version": __version__,
            "app_env": settings.app_env,
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "hproxy_mode": settings.hproxy_api_mode,
            "np_sandbox": settings.nowpayments_sandbox,
            "components": components,
        }
        if telegram_status in _BAD_COMPONENT_STATES:
            payload["telegram_last_error"] = _last_error(container, "bot")
        if reconciler_status in _BAD_COMPONENT_STATES:
            payload["reconciler_last_error"] = _last_error(container, "reconciler")

        if not db_ok:
            # Fallo de infraestructura: que Docker considere el contenedor
            # unhealthy (se reinicia entero). Es lo único que justifica 503.
            return JSONResponse(status_code=503, content=payload)
        # Telegram/conciliador caídos: 200 con status=degraded. Un reinicio de
        # contenedor no arregla un fallo del bot y rompería la API/IPN.
        return payload

    @app.post(settings.nowpayments_ipn_path + "/{path_token}")
    async def nowpayments_ipn(request: Request, path_token: str):
        if settings.nowpayments_ipn_path_token and path_token != settings.nowpayments_ipn_path_token:
            return JSONResponse(status_code=404, content={"error": "not_found"})
        if not settings.nowpayments_ipn_secret:
            logger.warning("IPN recibido sin NOWPAYMENTS_IPN_SECRET configurado: rechazado")
            return JSONResponse(status_code=503, content={"error": "ipn_not_configured"})
        raw = await request.body()
        signature = request.headers.get("x-nowpayments-sig")
        async with container.sessionmaker() as session:
            bundle = container.bundle(session)
            try:
                result = await bundle.payments.handle_ipn(raw, signature)
                await session.commit()
            except Exception:
                await session.rollback()
                logger.exception("Procesamiento IPN falló")
                return JSONResponse(status_code=200, content={"status": "error"})
        return JSONResponse(status_code=int(result.get("code", 200)), content={"status": result.get("status")})

    # Webhook de Telegram (opcional; por defecto long polling)
    @app.post(settings.bot_webhook_path)
    async def telegram_webhook(request: Request):
        dp = getattr(container, "dp", None)
        bot = getattr(container, "bot", None)
        if dp is None or bot is None:
            return JSONResponse(status_code=503, content={"error": "bot_not_ready"})
        if settings.bot_webhook_secret:
            header = request.headers.get("x-telegram-bot-api-secret-token", "")
            if header != settings.bot_webhook_secret:
                return JSONResponse(status_code=403, content={"error": "bad_secret"})
        try:
            from aiogram.types import Update

            update = Update.model_validate(await request.json(), context={"bot": bot})
        except Exception:
            return JSONResponse(status_code=400, content={"error": "bad_update"})
        await dp.feed_update(bot, update)
        return {"ok": True}

    return app
