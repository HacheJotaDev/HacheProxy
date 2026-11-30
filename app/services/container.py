"""Contenedor de servicios: une configuración, clientes, sesión y notificador.

Un único lugar para construir todas las dependencias (handlers, scheduler y
tests usan la misma construcción).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import Settings
from app.services.abuse import AbuseReport
from app.services.catalog import CatalogService
from app.services.crypto import SecretBox
from app.services.notifier import Notifier, NullNotifier
from app.services.orders import OrderService
from app.services.payments import PaymentService
from app.services.pricing import PricingService
from app.services.settings_service import SettingsService
from app.services.support import SupportTicket


@dataclass
class ServiceBundle:
    """Servicios ligados a una sesión concreta."""

    session: object
    settings: Settings
    settings_svc: SettingsService
    pricing: PricingService
    catalog: CatalogService
    orders: OrderService
    payments: PaymentService
    notifier: Notifier
    secret_box: SecretBox
    hproxy: object
    np: object


@dataclass
class AppContainer:
    settings: Settings
    sessionmaker: async_sessionmaker
    hproxy: object
    np: object
    notifier: Notifier = field(default_factory=NullNotifier)
    secret_box: SecretBox = field(default_factory=lambda: SecretBox(None))
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    reconcile_task: asyncio.Task | None = None
    # Bot de Telegram y dispatcher (asignados por run_bot; usado por el webhook)
    bot: object | None = None
    dp: object | None = None
    # Estado por componente para /health (BUG-004): escrito por TaskSupervisor
    # y por run_bot/Reconciler; formato: {"status": str, "since": iso,
    # "last_error": str|None, "restarts": int}
    component_state: dict = field(default_factory=dict)

    def bundle(self, session) -> ServiceBundle:
        settings_svc = SettingsService(session, self.settings)
        orders = OrderService(
            session, self.settings, settings_svc, self.hproxy, self.notifier, self.secret_box
        )
        payments = PaymentService(
            session, self.settings, settings_svc, self.np, self.notifier, orders
        )
        return ServiceBundle(
            session=session,
            settings=self.settings,
            settings_svc=settings_svc,
            pricing=orders.pricing,
            catalog=orders.catalog,
            orders=orders,
            payments=payments,
            notifier=self.notifier,
            secret_box=self.secret_box,
            hproxy=self.hproxy,
            np=self.np,
        )
