"""Configuración dinámica editable desde el panel de administrador (admin_settings).

Los valores por defecto vienen de las variables de entorno; el admin puede
sobrescribirlos en caliente. Dinero y porcentajes se guardan como cadenas
Decimal en JSON para conservar precisión.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy import select

from app.config import Settings
from app.db.models import AdminSetting
from app.logging_setup import get_logger

logger = get_logger(__name__)

TERMS_VERSION = "1.0-20261130"

SETTING_KEYS = {
    "global_markup_percent",
    "include_fees_in_price",
    "estimated_fee_percent",
    "min_profit_cents",
    "price_floor_cents",
    "nowpayments_enabled_currencies",
    "provider_balance_cents",
    "provider_min_balance_alert_cents",
    "live_orders_enabled",
    "catalog_auto_sync_hours",
    "terms_version",
    "provider_low_balance_alerted",
}

defaults_from_env = {
    "include_fees_in_price": False,
    "estimated_fee_percent": "0.50",
    "min_profit_cents": 0,
    "price_floor_cents": 0,
    "nowpayments_enabled_currencies": [],
    "provider_min_balance_alert_cents": 1000,
    "catalog_auto_sync_hours": None,  # se inicializa del entorno
    "terms_version": TERMS_VERSION,
    "provider_low_balance_alerted": False,
}


class SettingsService:
    def __init__(self, session, settings: Settings):
        self.session = session
        self.settings = settings

    async def get(self, key: str, default: Any = None) -> Any:
        row = await self.session.get(AdminSetting, key)
        if row is None:
            return default
        value = row.value
        if isinstance(value, dict) and "v" in value:
            return value["v"]
        return value

    async def set(self, key: str, value: Any, updated_by: int | None = None) -> None:
        row = await self.session.get(AdminSetting, key)
        if row is None:
            row = AdminSetting(key=key, value={"v": value}, updated_by=updated_by)
            self.session.add(row)
        else:
            row.value = {"v": value}
            row.updated_by = updated_by

    # ---------------- helpers tipados ----------------

    async def get_markup_percent(self) -> Decimal:
        raw = await self.get("global_markup_percent")
        if raw is None:
            return self.settings.markup_percent
        try:
            return Decimal(str(raw))
        except Exception:  # pragma: no cover
            return self.settings.markup_percent

    async def get_include_fees(self) -> bool:
        return bool(await self.get("include_fees_in_price", defaults_from_env["include_fees_in_price"]))

    async def get_fee_percent(self) -> Decimal:
        raw = await self.get("estimated_fee_percent", defaults_from_env["estimated_fee_percent"])
        try:
            return Decimal(str(raw))
        except Exception:  # pragma: no cover
            return Decimal("0.50")

    async def get_min_profit_cents(self) -> int:
        return int(await self.get("min_profit_cents", defaults_from_env["min_profit_cents"]))

    async def get_price_floor_cents(self) -> int:
        return int(await self.get("price_floor_cents", defaults_from_env["price_floor_cents"]))

    async def get_enabled_currencies(self) -> list[str]:
        raw = await self.get("nowpayments_enabled_currencies", []) or []
        return [str(c).lower() for c in raw]

    async def get_live_orders_enabled(self) -> bool:
        return bool(await self.get("live_orders_enabled", self.settings.live_orders_enabled))

    async def get_provider_balance_cents(self) -> int | None:
        raw = await self.get("provider_balance_cents", None)
        return int(raw) if raw is not None else None

    async def get_provider_min_balance_cents(self) -> int:
        return int(await self.get("provider_min_balance_alert_cents", 1000))

    async def get_terms_version(self) -> str:
        return str(await self.get("terms_version", TERMS_VERSION))

    async def ensure_defaults(self) -> None:
        """Inserta valores por defecto ausentes (idempotente)."""
        for key, value in defaults_from_env.items():
            if value is None:
                continue
            if await self.session.get(AdminSetting, key) is None:
                await self.set(key, value)
        if await self.session.get(AdminSetting, "global_markup_percent") is None:
            await self.set("global_markup_percent", str(self.settings.markup_percent))
        if await self.session.get(AdminSetting, "live_orders_enabled") is None:
            await self.set("live_orders_enabled", self.settings.live_orders_enabled)
        if await self.session.get(AdminSetting, "catalog_auto_sync_hours") is None:
            await self.set("catalog_auto_sync_hours", self.settings.catalog_sync_hours)
