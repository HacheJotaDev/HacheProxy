"""Tareas periódicas de conciliación (una sola asyncio task, consumo mínimo).

Cada ciclo (RECONCILE_INTERVAL_MINUTES):
1. Re-verifica pagos abiertos contra la API de NOWPayments (nunca confía solo en IPN).
2. Consulta órdenes en aprovisionamiento demoradas (polling de GET /orders/{id}).
3. Cancela pedidos awaiting_payment vencidos.
4. Sincroniza el balance del proveedor y alerta si es insuficiente.
5. Sincroniza el catálogo si está desactualizado.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.logging_setup import get_logger
from app.services.container import AppContainer

logger = get_logger(__name__)


class Reconciler:
    def __init__(self, container: AppContainer):
        self.container = container
        self._stop = asyncio.Event()
        self._last_catalog_sync: datetime | None = None

    def stop(self) -> None:
        self._stop.set()

    async def run_forever(self) -> None:
        interval = max(60, self.container.settings.reconcile_interval_minutes * 60)
        logger.info("Conciliador iniciado (intervalo %ss)", interval)
        # Primer ciclo rápido para recuperar reinicios
        await self._safe_tick()
        # BUG-004: publicar estado real para /health tras el primer ciclo OK.
        from app.services.supervisor import set_component

        set_component(self.container, "reconciler", "running")
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            await self._safe_tick()

    async def _safe_tick(self) -> None:
        try:
            await self.tick()
        except Exception:
            logger.exception("Ciclo de conciliación falló (se reintenta en el próximo ciclo)")

    async def tick(self) -> dict:
        report: dict = {}
        async with self.container.sessionmaker() as session:
            bundle = self.container.bundle(session)

            report["payments"] = await bundle.payments.reconcile_pending()

            # Órdenes en aprovisionamiento demoradas: poll de estado del proveedor
            # v1.6.6 (BUG-06): el fallo de UNA orden no detiene el polling de las demás.
            stuck = await bundle.orders.stuck_provisioning(older_than_minutes=3)
            polled = 0
            failed = 0
            for order in stuck:
                try:
                    await bundle.orders.poll_provider_order(order)
                    polled += 1
                except Exception as exc:
                    failed += 1
                    logger.warning(
                        "Poll de aprovisionamiento falló para el pedido %s: %s",
                        getattr(order, "number", order.id), exc,
                    )
            report["provisioning_polled"] = polled
            if failed:
                report["provisioning_polled_failed"] = failed

            # Pedidos vencidos sin pago
            report["expired_cancelled"] = await bundle.payments.expire_stale_orders()

            # Balance del proveedor + alerta de insuficiencia
            report["balance"] = await self._sync_provider_balance(bundle)

            # Catálogo por antigüedad
            report["catalog"] = await self._maybe_sync_catalog(bundle)
            # v1.4.0: costes frescos contra el price door (máx. cada 12 h).
            if report["catalog"].get("ok"):
                report["costs"] = await self._maybe_verify_costs(bundle)

            await session.commit()
        return report

    async def _maybe_verify_costs(self, bundle) -> dict:
        """v1.4.0 (BUG-01): re-verifica costes si hace más de 12 h.

        Docs oficiales: los precios se refrescan a diario («from the day's
        price refresh»). La verificación es de solo lectura (GET /price por
        producto disponible) y solo se repite si la última tiene más de 12 h
        — sin martillear el price door en cada ciclo.
        """
        rows = [p for p in await bundle.catalog.all_products(limit=500) if p.available]
        now = datetime.now(timezone.utc)
        # SQLite devuelve datetimes sin zona: se reinterpretan como UTC.
        def _aware(dt):
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        freshest = max(
            (_aware(p.cost_verified_at) for p in rows if p.cost_verified_at), default=None
        )
        if freshest is not None and (now - freshest).total_seconds() < 12 * 3600:
            return {"ok": True, "skipped": True}
        # v1.8.1 (BUG-SYNC-2): verify_costs exige el proveedor (price door).
        # Se llamaba sin él: TypeError en cada re-verificación de 12 h, el
        # ciclo entero abortaba (rollback incluido) y los costos nunca se
        # refrescaban solos.
        result = await bundle.catalog.verify_costs(self.container.hproxy)
        return {"ok": True, **{k: result[k] for k in ("verified", "pending", "failed")}}

    async def _sync_provider_balance(self, bundle) -> dict:
        try:
            balance = await self.container.hproxy.reseller_balance()
        except Exception as exc:
            logger.warning("No se pudo leer el balance del proveedor: %s", exc)
            return {"ok": False}
        current = await bundle.settings_svc.get_provider_balance_cents()
        await bundle.settings_svc.set("provider_balance_cents", balance.balance_cents)
        threshold = await bundle.settings_svc.get_provider_min_balance_cents()
        alerted = bool(await bundle.settings_svc.get("provider_low_balance_alerted", False))
        if balance.balance_cents < threshold and not alerted:
            await bundle.notifier.admin_alert(
                f"🚨 SALDO DEL PROVEEDOR INSUFICIENTE: {balance.balance_cents / 100:.2f} USD "
                f"(umbral {threshold / 100:.2f}). Los pedidos pasarán a revisión si se agota."
            )
            await bundle.settings_svc.set("provider_low_balance_alerted", True)
        elif balance.balance_cents >= threshold and alerted:
            await bundle.settings_svc.set("provider_low_balance_alerted", False)
            # v1.3.1: el saldo se recuperó — se rearma también la alerta de
            # ventas bloqueadas por saldo insuficiente (payments.py).
            if await bundle.settings_svc.get("provider_block_alerted", False):
                await bundle.settings_svc.set("provider_block_alerted", False)
            await bundle.notifier.admin_alert("✅ Saldo del proveedor restaurado por encima del umbral.")
        return {"ok": True, "balance_cents": balance.balance_cents, "previous": current}

    async def _maybe_sync_catalog(self, bundle) -> dict:
        hours = int(await bundle.settings_svc.get("catalog_auto_sync_hours", 12) or 12)
        from app.db.models import Product

        res = await bundle.session.execute(select(func.max(Product.last_synced_at)))
        last = res.scalar_one_or_none()
        now = datetime.now(timezone.utc)
        if last is not None:
            if last.tzinfo is None:  # SQLite devuelve datetimes naive
                last = last.replace(tzinfo=timezone.utc)
            if (now - last).total_seconds() < hours * 3600:
                return {"ok": True, "skipped": True}
        result = await bundle.catalog.sync_catalog(self.container.hproxy)
        if result.get("ok"):
            self._last_catalog_sync = now
        return result
