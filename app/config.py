"""Configuración central vía Pydantic Settings (variables de entorno / .env).

Reglas:
- Ningún secreto en el código: todo llega por entorno.
- En producción (APP_ENV=production) se exigen los valores críticos.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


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
    # v1.6.7: moneda de pago FIJA (p. ej. «ltc»). Configurada, cada factura se
    # completa con POST /v1/invoice-payment (endpoint oficial, solo x-api-key)
    # y el payment_id queda guardado DESDE LA CREACIÓN: la verificación
    # (GET /v1/payment/{id}) y la conciliación funcionan ÚNICAMENTE con la
    # API key — el email y la contraseña del panel NO son necesarios.
    # Vacío = modo compatible v1.6.0: la moneda se elige en la página alojada
    # de NOWPayments y el pago se descubre por IPN (o por el JWT opcional).
    nowpayments_pay_currency: str = ""
    # OPCIONAL (v1.6.7, antes obligatorio de facto en v1.6.6): credenciales del
    # PANEL para el JWT que exige GET /v1/payment/ (listado de pagos). SOLO se
    # usan como vía de RESPALDO para descubrir pagos de facturas sin
    # payment_id conocido. El bot funciona sin ellas si NOWPAYMENTS_PAY_CURRENCY
    # está configurado o si el IPN entrega el payment_id.
    nowpayments_auth_email: str = ""
    nowpayments_auth_password: str = ""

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
    def ipn_callback_url(self) -> str | None:
        """URL de IPN de NOWPayments: base pública + ruta + token de ruta.

        La firma HMAC sigue siendo la primera barrera; el token aleatorio en la
        ruta evita escaneos de bots genéricos contra el endpoint.
        """
        if not self.public_base_url:
            return None
        base = self.public_base_url.rstrip("/")
        token_part = f"/{self.nowpayments_ipn_path_token}" if self.nowpayments_ipn_path_token else ""
        return f"{base}{self.nowpayments_ipn_path}{token_part}"

    @property
    def telegram_webhook_url(self) -> str | None:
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
            # v1.6.7: el email y la contraseña del panel son OPCIONALES. La
            # arquitectura recomendada crea el pago desde la factura
            # (POST /v1/invoice-payment, solo x-api-key) y el payment_id queda
            # conocido desde la creación. El aviso solo procede cuando NO hay
            # moneda fija (facturas sin pago pre-creado) Y tampoco credenciales
            # JWT: entonces el descubrimiento depende del IPN.
            if not self.nowpayments_pay_currency and not (
                self.nowpayments_auth_email and self.nowpayments_auth_password
            ):
                problems.append(
                    "Modo factura simple: sin NOWPAYMENTS_PAY_CURRENCY el pago solo se crea "
                    "cuando el cliente elige la moneda en la página de NOWPayments y el "
                    "payment_id llega por IPN (o por el JWT opcional de "
                    "NOWPAYMENTS_AUTH_EMAIL/NOWPAYMENTS_AUTH_PASSWORD). Se recomienda "
                    "configurar NOWPAYMENTS_PAY_CURRENCY: el pago se crea desde la factura "
                    "(POST /v1/invoice-payment) con payment_id conocido y se verifica con "
                    "solo la API key (GET /v1/payment/{id}) — sin email ni contraseña."
                )
        # v1.2.0: PUBLIC_BASE_URL es OPCIONAL. Sin dominio público el bot
        # emite pagos directos (POST /v1/payment, con payment_id consultable)
        # y la conciliación funciona por consulta; sin IPN no se usan las
        # facturas alojadas (su payment_id solo llega por webhook, porque
        # GET /invoice/{id} no existe en la API real).
        if self.public_base_url and not self.public_base_url.startswith("https://"):
            problems.append(
                "PUBLIC_BASE_URL configurado sin HTTPS: los webhooks IPN de "
                "NOWPayments exigen HTTPS con certificado válido."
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
            if self.public_base_url and not self.nowpayments_ipn_path_token:
                problems.append(
                    "PUBLIC_BASE_URL configurado sin NOWPAYMENTS_IPN_PATH_TOKEN: "
                    "se recomienda el token aleatorio en la ruta del IPN."
                )
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()


def build_settings(_env_file=None, **overrides) -> Settings:
    """Fábrica para pruebas: permite sobrescribir campos sin tocar el entorno."""
    return Settings(_env_file=_env_file, **overrides)
