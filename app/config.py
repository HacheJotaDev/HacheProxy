"""Configuración central vía Pydantic Settings (variables de entorno / .env).

Reglas:
- Ningún secreto en el código: todo llega por entorno.
- En producción (APP_ENV=production) se exigen los valores críticos.
"""

from __future__ import annotations

import socket
import urllib.request
from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# ═════════════════════════════════════════════════════════════
#  v1.6.9 — AUTO-DETECCIÓN DE LA IP PÚBLICA DEL VPS (modelo BotUlp)
# ═════════════════════════════════════════════════════════════
#  Si PUBLIC_BASE_URL está vacía, la URL de callback IPN se construye con la
#  IP pública detectada al arrancar + el puerto de la API. Ideal cuando la
#  VPS cambia o no tiene dominio: la factura alojada de NOWPayments SIEMPRE
#  nace con su ipn_callback_url individual (sin depender del webhook global
#  de la cuenta, configuración idéntica a la del proyecto BotUlp).
#  Documentación oficial NOWPayments (HelpCenter «IPN and how to setup»):
#  el callback NO exige HTTPS — exige una URL PÚBLICA (no localhost), sin
#  autorización en el camino, respuesta ≤3000 ms y, si hay firewall
#  (p. ej. Cloudflare), permitir las IPs de NOWPayments:
#  51.89.194.21 · 51.75.77.69 · 138.201.172.58 · 65.21.158.36.
# ═════════════════════════════════════════════════════════════

_PUBLIC_IP_CACHE: str = ""

# Servicios externos que devuelven la IP tal como la ve Internet (la buena
# para webhooks). Orden de intentos; el primero que responda gana.
_PUBLIC_IP_SERVICES = (
    "https://api.ipify.org?format=text",
    "https://ifconfig.me/ip",
    "https://ipinfo.io/ip",
    "https://checkip.amazonaws.com",
    "https://icanhazip.com",
)


def _is_valid_ipv4(ip: str) -> bool:
    """Validación básica de una IPv4 pública (rechaza HTML/errores)."""
    if not ip or ip.startswith("<") or ip.startswith("{"):
        return False
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False


def _detect_public_ip(timeout: float = 3.0) -> str:
    """Detecta la IP pública del VPS (modelo BotUlp).

    Orden de intentos:
    1. Servicios externos (ipify, ifconfig.me, ipinfo.io, amazonaws,
       icanhazip): devuelven la IP tal como la ve Internet.
    2. Socket UDP hacia 8.8.8.8: IP de salida local (en la mayoría de las
       VPS coincide con la pública).

    El resultado se cachea en _PUBLIC_IP_CACHE para no repetir consultas.
    Síncrono a propósito: se llama UNA vez al arrancar (via asyncio.to_thread
    desde app.main), nunca en el camino caliente de la API.
    """
    global _PUBLIC_IP_CACHE
    if _PUBLIC_IP_CACHE:
        return _PUBLIC_IP_CACHE

    for url in _PUBLIC_IP_SERVICES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ip = resp.read().decode("utf-8", errors="ignore").strip()
                if _is_valid_ipv4(ip):
                    _PUBLIC_IP_CACHE = ip
                    return ip
        except Exception:  # noqa: BLE001 — un servicio caído no debe abortar el arranque
            continue

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if _is_valid_ipv4(ip):
            _PUBLIC_IP_CACHE = ip
            return ip
    except Exception:  # noqa: BLE001
        pass

    return ""


def reset_public_ip_cache() -> None:
    """Limpia la caché (solo para pruebas)."""
    global _PUBLIC_IP_CACHE
    _PUBLIC_IP_CACHE = ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Núcleo ---
    app_env: Literal["development", "staging", "production"] = "development"
    log_level: str = "INFO"

    # --- Bot de Telegram ---
    bot_token: str = ""
    admin_ids: str = ""
    bot_webhook_enabled: bool = False
    bot_webhook_path: str = "/webhook/telegram"
    bot_webhook_secret: str = ""

    # --- API interna ---
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    public_base_url: str = ""
    # v1.6.9 (modelo BotUlp): IP pública detectada AL ARRANCAR cuando
    # PUBLIC_BASE_URL está vacía (la fija app.main con la detección de más
    # arriba). También puede fijarse a mano en .env para una VPS con NAT
    # (puerto 1:1) donde la detección devolvería la IP equivocada.
    auto_public_ip: str = ""
    # v1.6.9: binding con el que docker-compose publica el puerto de la API
    # (interpolación ${API_PUBLISH_BIND:-127.0.0.1}). Sirve SOLO para el
    # diagnóstico: con callback directo http://IP:puerto y binding 127.0.0.1,
    # los callbacks de NOWPayments no pueden llegar (aviso en validate_runtime).
    api_publish_bind: str = "127.0.0.1"

    # --- Base de datos ---
    database_url: str = "sqlite+aiosqlite:///./hj_proxy_store_dev.db"

    # --- HProxy ---
    hproxy_api_key: str = ""
    hproxy_api_mode: Literal["mock", "live"] = "mock"
    hproxy_api_base_url: str = "https://hproxy.com/api/v1"
    hproxy_customer_prefix: str = "tg"

    # --- NOWPayments ---
    nowpayments_api_key: str = ""
    nowpayments_ipn_secret: str = ""
    nowpayments_sandbox: bool = True
    nowpayments_ipn_path: str = "/webhook/nowpayments"
    nowpayments_ipn_path_token: str = ""
    # v1.6.8 (modelo BotUlp): las ÚNICAS credenciales de la pasarela son la API
    # key (x-api-key) y el IPN Secret (firma HMAC-SHA512 del webhook). NO existe
    # ninguna variable para el email/contraseña del panel ni para fijar moneda:
    # el cliente elige LIBREMENTE la criptomoneda en la página alojada y el
    # payment_id llega por el IPN firmado.

    # --- Comercio ---
    markup_percent: Decimal = Decimal("100")
    live_orders_enabled: bool = False
    price_drift_tolerance_percent: Decimal = Decimal("0")
    payment_expiry_hours: int = 24

    # --- Operación ---
    reconcile_interval_minutes: int = 10
    catalog_sync_hours: int = 12
    rate_limit_per_minute: int = 30
    max_open_orders_per_user: int = 3
    max_order_amount_cents: int = 50000
    daily_purchase_limit_cents: int = 100000

    # --- Seguridad ---
    data_encryption_key: str = ""

    # --- Auto-actualización (/updateBot, v1.7.0) ---
    # Repositorio y rama de los que el bot se actualiza a sí mismo (solo
    # admins). GITHUB_TOKEN es OPCIONAL: para repos privados o para evitar el
    # límite de peticiones anónimas de GitHub; NUNCA se loguea.
    update_repo: str = "HacheJotaDev/HacheProxy"
    update_branch: str = "main"
    github_token: str = ""

    # --- Contacto ---
    support_username: str = ""

    # ---------- Propiedades derivadas ----------

    @property
    def admin_id_list(self) -> list[int]:
        out: list[int] = []
        for chunk in (self.admin_ids or "").replace(";", ",").split(","):
            chunk = chunk.strip()
            if chunk.isdigit():
                out.append(int(chunk))
        return out

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def nowpayments_base_url(self) -> str:
        if self.nowpayments_sandbox:
            return "https://api-sandbox.nowpayments.io/v1"
        return "https://api.nowpayments.io/v1"

    @property
    def nowpayments_environment(self) -> str:
        """Etiqueta legible del entorno de NOWPayments (para diagnóstico).

        v1.1.1 (ERROR-403): sandbox y producción son entornos SEPARADOS con
        credenciales propias. El mismatch clave↔entorno es la causa nº1 de
        «403 Invalid api key» al crear facturas.
        """
        return "sandbox" if self.nowpayments_sandbox else "producción"

    @property
    def ipn_base_url(self) -> str:
        """v1.6.9 (modelo BotUlp): base de la URL de callback IPN.

        Prioridad:
        1. PUBLIC_BASE_URL (dominio propio, idealmente HTTPS vía Nginx+certbot:
           reutiliza deploy/nginx.conf tal cual).
        2. IP pública detectada al arrancar + puerto de la API →
           http://IP:PUERTO (callback DIRECTO, sin Nginx). La documentación
           oficial de NOWPayments NO exige HTTPS para el callback: exige URL
           pública, sin autorización y respuesta ≤3000 ms (verificado en el
           HelpCenter «IPN and how to setup», v1.6.9).
        Vacío si no hay dominio ni IP detectable: la factura nace sin callback
        (mismo comportamiento de reserva que v1.6.8).
        """
        if self.public_base_url:
            return self.public_base_url.rstrip("/")
        if self.auto_public_ip:
            return f"http://{self.auto_public_ip}:{self.api_port}"
        return ""

    @property
    def ipn_callback_url(self) -> str | None:
        """URL de IPN de NOWPayments: base + ruta + token de ruta.

        v1.6.9: la base puede ser el dominio (PUBLIC_BASE_URL) o la IP pública
        detectada automáticamente (modelo BotUlp). La firma HMAC sigue siendo
        la primera barrera; el token aleatorio en la ruta evita escaneos de
        bots genéricos contra el endpoint.
        """
        base = self.ipn_base_url
        if not base:
            return None
        token_part = f"/{self.nowpayments_ipn_path_token}" if self.nowpayments_ipn_path_token else ""
        return f"{base}{self.nowpayments_ipn_path}{token_part}"

    @property
    def telegram_webhook_url(self) -> str | None:
        # Sin cambios en v1.6.9: el webhook de TELEGRAM sí exige HTTPS
        # (requisito real de la Bot API), así que SOLO usa PUBLIC_BASE_URL —
        # la IP detectada nunca se usa aquí.
        if not self.public_base_url:
            return None
        return f"{self.public_base_url.rstrip('/')}{self.bot_webhook_path}"

    def reseller_customer_id(self, telegram_id: int) -> str:
        """Identificador estable del cliente final ante HProxy (<=64 chars)."""
        return f"{self.hproxy_customer_prefix}-{telegram_id}"

    def validate_runtime(self) -> list[str]:
        """Advertencias/errores de configuración que no impiden arrancar en dev."""
        problems: list[str] = []
        # v1.1.1 (ERROR-403): un 403 «Invalid api key» casi siempre es un
        # desajuste clave↔entorno, no una clave rota. Se avisa SIEMPRE que hay
        # clave configurada, porque es una trampa silenciosa en cualquier
        # entorno (la clave funciona, pero solo en su propio entorno).
        if self.nowpayments_api_key:
            problems.append(
                f"NOWPayments apunta al entorno «{self.nowpayments_environment}» "
                f"({self.nowpayments_base_url}): la clave API debe haberse generado en ese "
                "mismo entorno, o la pasarela responderá 403 «Invalid api key».")
            # v1.6.9 (modelo BotUlp): el callback IPN YA NO depende de un
            # dominio configurado — con PUBLIC_BASE_URL vacío se detecta la IP
            # pública al arrancar y la factura nace con
            # http://IP:PUERTO/webhook/nowpayments[/token]. Solo si TAMBIÉN
            # falla la detección la factura se registra sin callback.
            if not self.ipn_callback_url:
                problems.append(
                    "PUBLIC_BASE_URL vacío y sin IP pública detectable: las facturas se "
                    "registran SIN callback IPN y el payment_id NO podrá llegar "
                    "automáticamente (queda la recuperación manual del admin con el "
                    "payment_id del panel). Revisa la salida a Internet de la VPS o fija "
                    "AUTO_PUBLIC_IP/PUBLIC_BASE_URL a mano."
                )
            elif not self.nowpayments_ipn_secret:
                problems.append(
                    "NOWPAYMENTS_IPN_SECRET vacío: si llegara un callback de NOWPayments NO "
                    "podría verificarse su firma HMAC-SHA512 y sería rechazado. Configura el "
                    "IPN Secret del panel (misma clave en el panel y en la tienda)."
                )
            elif self.public_base_url and not self.nowpayments_ipn_path_token:
                problems.append(
                    "Callback IPN configurado sin NOWPAYMENTS_IPN_PATH_TOKEN: se "
                    "recomienda el token aleatorio en la ruta del IPN."
                )
            # v1.6.9: con callback DIRECTO (IP detectada), el puerto de la API
            # debe ser alcanzable desde Internet. En Docker Compose el binding
            # por defecto es 127.0.0.1: los callbacks NO llegarían.
            if not self.public_base_url and self.auto_public_ip and self.api_publish_bind.strip() in (
                "127.0.0.1", "localhost",
            ):
                problems.append(
                    f"Callback IPN directo http://{self.auto_public_ip}:{self.api_port} con el "
                    "puerto de la API publicado SOLO en 127.0.0.1 (docker-compose): NOWPayments "
                    "no podrá alcanzarlo. Publica el puerto a Internet poniendo "
                    "API_PUBLISH_BIND=0.0.0.0 en .env (o usa dominio + Nginx con PUBLIC_BASE_URL)."
                )
        # v1.6.9: la documentación oficial de NOWPayments NO exige HTTPS para
        # el callback IPN (exige URL pública, sin autorización, ≤3000 ms). El
        # aviso pasa a RECOMENDACIÓN (confidencialidad del cuerpo en tránsito;
        # la autenticidad ya la garantiza la firma HMAC). El webhook de
        # TELEGRAM sí exige HTTPS real (Bot API), y ese sigue validado por
        # telegram_webhook_url → solo PUBLIC_BASE_URL.
        if self.public_base_url and not self.public_base_url.startswith("https://"):
            problems.append(
                "PUBLIC_BASE_URL sin HTTPS: para el IPN de NOWPayments es válido (la firma "
                "HMAC protege la autenticidad), pero se RECOMIENDA HTTPS vía Nginx+certbot "
                "(deploy/nginx.conf) para cifrar el cuerpo de las notificaciones."
            )
        if self.hproxy_api_key and self.hproxy_api_mode == "mock":
            problems.append(
                "HPROXY_API_KEY configurada con HPROXY_API_MODE=mock: el proveedor "
                "sigue SIMULADO (catálogo demo, saldo simulado)."
            )
        if self.is_production:
            if not self.bot_token:
                problems.append("BOT_TOKEN vacío en producción")
            if not self.database_url.startswith("postgresql"):
                problems.append("DATABASE_URL debe ser PostgreSQL en producción")
            if self.hproxy_api_mode != "live":
                # v1.3.0: el arranque se niega con simuladores; aviso adelantado.
                problems.append("HPROXY_API_MODE=mock en producción: el arranque se niega (v1.3.0)")
            if self.hproxy_api_mode == "live" and not self.hproxy_api_key:
                problems.append("HPROXY_API_MODE=live sin HPROXY_API_KEY")
            if not self.nowpayments_api_key:
                problems.append("Falta NOWPAYMENTS_API_KEY en producción: el arranque se niega (v1.3.0)")
            if not self.nowpayments_sandbox and not self.nowpayments_ipn_secret:
                problems.append("NOWPayments en producción sin IPN secret: las notificaciones no serán verificables")
            if self.nowpayments_api_key and not self.nowpayments_ipn_path_token and self.ipn_callback_url:
                problems.append(
                    "Callback IPN activo sin NOWPAYMENTS_IPN_PATH_TOKEN: "
                    "se recomienda el token aleatorio en la ruta del IPN."
                )
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()


def build_settings(_env_file=None, **overrides) -> Settings:
    """Fábrica para pruebas: permite sobrescribir campos sin tocar el entorno."""
    return Settings(_env_file=_env_file, **overrides)
