"""Operaciones del panel: catálogo, clientes, incidencias, mantenimiento,
exportación e auditoría. Todo protegido por AdminFilter (definido en admin.py
para el router principal; aquí se aplica el mismo filtro)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.types import BufferedInputFile, CallbackQuery
from sqlalchemy import select

from app.bot.keyboards import AdminCB, kb, btn
from app.bot.middlewares import AdminFilter
from app.bot.utils import STATUS_LABELS, esc, safe_edit
from app.db.models import AbuseReport, Order, SupportTicket, User, WebhookEvent
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services import abuse as abuse_service
from app.services import audit, ledger
from app.services import support as support_service
from app.services import users as users_service
from app.services.reports import export_ledger_csv, export_orders_csv, export_payments_csv

logger = get_logger(__name__)

router = Router(name="admin_ops")
router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())


# ---------------------------------------------------------------- catálogo


@router.callback_query(AdminCB.filter(F.section == "catalog"))
async def catalog_section(call: CallbackQuery, callback_data: AdminCB, bundle):
    action = callback_data.action or ""
    if action == "toggle":
        pid = int(callback_data.arg)
        product = await bundle.catalog.get(pid)
        if product:
            await bundle.catalog.set_enabled(pid, not product.enabled, actor_id=call.from_user.id)
        await call.answer("Actualizado")
        await catalog_section(call, AdminCB(section="catalog"), bundle)
        return
    if action == "markup":
        from app.bot.states import AdminStates
        from aiogram.fsm.context import FSMContext

        pid = int(callback_data.arg)
        await state.update_data(intent=f"product_markup:{pid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message,
                        f"Envía el recargo % para el producto #{pid} (o 'quitar' para heredar):",
                        reply_markup=None)
        await call.answer()
        return
    if action == "sync":
        result = await bundle.catalog.sync_catalog(bundle.hproxy, actor_id=call.from_user.id)
        await call.answer("Sincronizado" if result.get("ok") else "Fallo de sincronización", show_alert=True)
        await catalog_section(call, AdminCB(section="catalog"), bundle)
        return

    products = await bundle.catalog.all_products(limit=12)
    lines = ["<b>🗂️ Catálogo</b> (12 primeros)\n"]
    rows = []
    for p in products:
        mark = "✅" if p.enabled else "❌"
        avail = "" if p.available else " (proveedor: no disponible)"
        lines.append(
            f"{mark} #{p.id} <b>{esc(p.name or p.provider_product_id)}</b> — {esc(p.category)} — "
            f"costo {fmt_usd(p.cost_cents)}/{esc(p.unit)}{avail}"
        )
        rows.append([
            btn(f"{'⏸️ Deshabilitar' if p.enabled else '▶️ Habilitar'} #{p.id}",
                AdminCB(section="catalog", action="toggle", arg=str(p.id)).pack()),
            btn(f"🧮 Recargo #{p.id}", AdminCB(section="catalog", action="markup", arg=str(p.id)).pack()),
        ])
    rows.append([btn("🔄 Sincronizar con HProxy", AdminCB(section="catalog", action="sync").pack())])
    rows.append([btn("⬅️ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))
    await call.answer()


# ---------------------------------------------------------------- clientes


@router.callback_query(AdminCB.filter(F.section == "clients"))
async def clients_section(call: CallbackQuery, callback_data: AdminCB, bundle):
    action = callback_data.action or ""
    if action == "view":
        uid = int(callback_data.arg)
        target = await bundle.session.get(User, uid)
        if target is None:
            await call.answer("No encontrado", show_alert=True)
            return
        stats = await users_service.user_stats(bundle.session, target)
        text = (
            f"<b>👤 Usuario</b>\n"
            f"• Telegram: <code>{target.telegram_id}</code> @{esc(target.username or '')}\n"
            f"• Estado: {target.status}\n"
            f"• Motivo suspensión: {esc(target.suspension_reason or '—')}\n"
            f"• Pedidos: {stats['total_orders']} | gastado: {fmt_usd(stats['total_spent_cents'])}"
        )
        rows = []
        if target.status == "active":
            rows.append([btn("⛔ Suspender", AdminCB(section="clients", action="suspend", arg=str(uid)).pack())])
        else:
            rows.append([btn("✅ Reactivar", AdminCB(section="clients", action="unsuspend", arg=str(uid)).pack())])
        rows.append([btn("⬅️ Clientes", AdminCB(section="clients").pack())])
        await safe_edit(call.message, text, kb(rows))
        await call.answer()
        return
    if action == "suspend":
        from app.bot.states import AdminStates
        from aiogram.fsm.context import FSMContext

        uid = int(callback_data.arg)
        await state.update_data(intent=f"suspend:{uid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, "Envía el motivo de suspensión:", reply_markup=None)
        await call.answer()
        return
    if action == "unsuspend":
        uid = int(callback_data.arg)
        target = await bundle.session.get(User, uid)
        if target:
            await users_service.unsuspend(bundle.session, target, actor_id=call.from_user.id)
        await call.answer("Reactivado")
        await clients_section(call, AdminCB(section="clients", action="view", arg=str(uid)), bundle)
        return

    users = await users_service.list_users(bundle.session, limit=10)
    lines = ["<b>👥 Últimos clientes</b>\n"]
    rows = []
    for u in users:
        mark = "" if u.status == "active" else " ⛔"
        lines.append(f"• {u.role == 'admin' and '🛠️' or '👤'} <code>{u.telegram_id}</code> @{esc(u.username or '')}{mark}")
        rows.append([btn(f"Ver {u.telegram_id}", AdminCB(section="clients", action="view", arg=str(u.id)).pack())])
    rows.append([btn("⬅️ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))
    await call.answer()


# ---------------------------------------------------------------- incidencias


@router.callback_query(AdminCB.filter(F.section == "incidents"))
async def incidents_section(call: CallbackQuery, callback_data: AdminCB, bundle, state=None):
    action = callback_data.action or ""
    if action == "order":
        oid = int(callback_data.arg)
        order = await bundle.session.get(Order, oid)
        if order is None:
            await call.answer("No encontrado", show_alert=True)
            return
        target = await bundle.session.get(User, order.user_id)
        text = (
            f"<b>🔍 Pedido en revisión</b>\n{STATUS_LABELS.get(order.status, order.status)}\n"
            f"• Número: <code>{esc(order.number)}</code>\n"
            f"• Cliente: <code>{target.telegram_id if target else order.user_id}</code>\n"
            f"• Producto: {esc(order.provider_product_id)} x{order.quantity}\n"
            f"• Total: {fmt_usd(order.total_cents)} | Costo cotizado: {fmt_usd(order.cost_quote_cents)}\n"
            f"• Motivo: {esc(order.review_reason or '—')}\n"
            f"• Idempotencia: <code>{esc(order.idempotency_key or '')}</code>"
        )
        rows = []
        if order.status == "review":
            rows.append([btn("🔁 Reintentar aprovisionamiento", AdminCB(section="incidents", action="retry", arg=str(oid)).pack()),
                         btn("↩️ Reembolsar", AdminCB(section="incidents", action="refund", arg=str(oid)).pack())])
        rows.append([btn("⬅️ Incidencias", AdminCB(section="incidents").pack())])
        await safe_edit(call.message, text, kb(rows))
        await call.answer()
        return
    if action == "retry":
        oid = int(callback_data.arg)
        order = await bundle.session.get(Order, oid)
        if order:
            ok = await bundle.orders.admin_retry_provisioning(order, admin_id=call.from_user.id)
            await call.answer("Reintento lanzado" if ok else "No permitido en este estado", show_alert=True)
        return
    if action == "refund":
        oid = int(callback_data.arg)
        order = await bundle.session.get(Order, oid)
        if order:
            ok = await bundle.orders.admin_cancel_and_revoke(order, admin_id=call.from_user.id,
                                                             reason="Reembolso decidido por el admin")
            await call.answer("Reembolso registrado" if ok else "No permitido en este estado", show_alert=True)
        await incidents_section(call, AdminCB(section="incidents"), bundle)
        return
    if action == "ticket":
        tid = int(callback_data.arg)
        ticket = await bundle.session.get(SupportTicket, tid)
        if ticket is None:
            await call.answer("No encontrado", show_alert=True)
            return
        from app.bot.states import AdminStates
        from aiogram.fsm.context import FSMContext

        target = await bundle.session.get(User, ticket.user_id)
        text = (
            f"<b>🛟 Ticket #{ticket.id}</b> [{ticket.status}]\n"
            f"De: <code>{target.telegram_id if target else ticket.user_id}</code>\n"
            f"Asunto: {esc(ticket.subject)}\n\n{esc(ticket.message[:800])}"
        )
        await state.update_data(intent=f"ticket_reply:{tid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, text + "\n\n✏️ Envía tu respuesta:", reply_markup=None)
        await call.answer()
        return
    if action == "abuse":
        rid = int(callback_data.arg)
        report = await bundle.session.get(AbuseReport, rid)
        if report is None:
            await call.answer("No encontrado", show_alert=True)
            return
        from app.bot.states import AdminStates
        from aiogram.fsm.context import FSMContext

        text = (
            f"<b>🚨 Reporte de abuso #{report.id}</b> [{report.status}]\n"
            f"• Categoría: {esc(report.category)}\n"
            f"• Detalles: {esc(report.details[:600])}\n"
        )
        rows = []
        if report.subject_user_id:
            rows.append([btn("⛔ Suspender al implicado",
                             AdminCB(section="clients", action="suspend", arg=str(report.subject_user_id)).pack())])
        rows.append([btn("⬅️ Incidencias", AdminCB(section="incidents").pack())])
        await state.update_data(intent=f"abuse_resolve:{rid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, text + "\n✏️ Envía la resolución:", kb(rows))
        await call.answer()
        return

    # Vista principal
    reviews = await bundle.orders.by_status("review", limit=5)
    tickets = await support_service.open_tickets(bundle.session, limit=5)
    reports = await abuse_service.open_reports(bundle.session, limit=5)
    lines = ["<b>🚨 Incidencias</b>\n"]
    rows = []
    lines.append(f"Pedidos en revisión: {len(reviews)}")
    for o in reviews:
        rows.append([btn(f"Ver pedido {esc(o.number)}", AdminCB(section="incidents", action="order", arg=str(o.id)).pack())])
    lines.append(f"Tickets abiertos: {len(tickets)}")
    for t in tickets:
        rows.append([btn(f"Responder ticket #{t.id}", AdminCB(section="incidents", action="ticket", arg=str(t.id)).pack())])
    lines.append(f"Reportes de abuso: {len(reports)}")
    for r in reports:
        rows.append([btn(f"Reporte #{r.id} ({esc(r.category)})", AdminCB(section="incidents", action="abuse", arg=str(r.id)).pack())])
    rows.append([btn("⬅️ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))
    await call.answer()


# ---------------------------------------------------------------- mantenimiento


@router.callback_query(AdminCB.filter(F.section == "maintenance"))
async def maintenance_section(call: CallbackQuery, callback_data: AdminCB, bundle, state=None):
    action = callback_data.action or ""
    if action == "toggle_live":
        current = await bundle.settings_svc.get_live_orders_enabled()
        new_value = not current
        await bundle.settings_svc.set("live_orders_enabled", new_value, updated_by=call.from_user.id)
        await audit.log(bundle.session, "setting.live_orders", actor_type="admin",
                        actor_id=call.from_user.id, entity_type="setting", data={"value": new_value})
        await call.answer(f"Aprovisionamiento real: {'ON' if new_value else 'OFF'}", show_alert=True)
        await maintenance_section(call, AdminCB(section="maintenance"), bundle)
        return
    if action == "sync_catalog":
        result = await bundle.catalog.sync_catalog(bundle.hproxy, actor_id=call.from_user.id)
        await call.answer("Sincronizado" if result.get("ok") else "Fallo", show_alert=True)
        await maintenance_section(call, AdminCB(section="maintenance"), bundle)
        return
    if action == "set_balance":
        from app.bot.states import AdminStates
        from aiogram.fsm.context import FSMContext

        await state.update_data(intent="provider_balance")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, "Envía el balance manual del proveedor en USD:", reply_markup=None)
        await call.answer()
        return
    if action == "set_min_balance":
        from app.bot.states import AdminStates
        from aiogram.fsm.context import FSMContext

        await state.update_data(intent="min_balance")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, "Envía el umbral de alerta de saldo en USD:", reply_markup=None)
        await call.answer()
        return

    live = await bundle.settings_svc.get_live_orders_enabled()
    balance = await bundle.settings_svc.get_provider_balance_cents()
    threshold = await bundle.settings_svc.get_provider_min_balance_cents()
    text = (
        "<b>🔧 Mantenimiento</b>\n\n"
        f"• Aprovisionamiento real (LIVE_ORDERS): <b>{'✅ ON' if live else '⛔ OFF'}</b>\n"
        f"• Balance proveedor: {fmt_usd(balance) if balance is not None else '—'}\n"
        f"• Umbral de alerta: {fmt_usd(threshold)}\n"
        f"• Modo proveedor: {esc(bundle.settings.hproxy_api_mode)}\n"
        f"• NOWPayments sandbox: <b>{bundle.settings.nowpayments_sandbox}</b>\n"
        f"• Tolerancia de precio: {bundle.settings.price_drift_tolerance_percent}%"
    )
    rows = [
        [btn("🔁 Aprovisionamiento: " + ("ON→OFF" if live else "OFF→ON"),
             AdminCB(section="maintenance", action="toggle_live").pack())],
        [btn("🔄 Sincronizar catálogo", AdminCB(section="maintenance", action="sync_catalog").pack())],
        [btn("💵 Balance manual", AdminCB(section="maintenance", action="set_balance").pack()),
         btn("🔔 Umbral saldo", AdminCB(section="maintenance", action="set_min_balance").pack())],
        [btn("⬅️ Panel", AdminCB(section="dash").pack())],
    ]
    await safe_edit(call.message, text, kb(rows))
    await call.answer()


# ---------------------------------------------------------------- exportación


@router.callback_query(AdminCB.filter(F.section == "export"))
async def export_section(call: CallbackQuery, callback_data: AdminCB, bundle):
    action = callback_data.action or ""
    now = datetime.now(timezone.utc)
    ranges = {"orders7": (7, "orders"), "orders30": (30, "orders"), "ledger30": (30, "ledger"), "payments30": (30, "payments")}
    if action in ranges:
        days, kind = ranges[action]
        start = now - timedelta(days=days)
        session = bundle.session
        if kind == "orders":
            data = await export_orders_csv(session, start, now)
            name = f"hj_orders_{days}d.csv"
        elif kind == "ledger":
            data = await export_ledger_csv(session, start, now)
            name = f"hj_ledger_{days}d.csv"
        else:
            data = await export_payments_csv(session, start, now)
            name = f"hj_payments_{days}d.csv"
        await call.message.answer_document(
            BufferedInputFile(data, filename=name), caption=f"Exportación {kind} ({days} días)"
        )
        await audit.log(bundle.session, "report.exported", actor_type="admin",
                        actor_id=call.from_user.id, entity_type="report", data={"kind": kind, "days": days})
        await call.answer()
        return
    rows = [
        [btn("📄 Pedidos 7 días", AdminCB(section="export", action="orders7").pack()),
         btn("📄 Pedidos 30 días", AdminCB(section="export", action="orders30").pack())],
        [btn("📄 Libro contable 30d", AdminCB(section="export", action="ledger30").pack()),
         btn("📄 Pagos 30d", AdminCB(section="export", action="payments30").pack())],
        [btn("⬅️ Panel", AdminCB(section="dash").pack())],
    ]
    await safe_edit(call.message, "<b>📤 Exportar informes (CSV)</b>", kb(rows))
    await call.answer()


# ---------------------------------------------------------------- auditoría


@router.callback_query(AdminCB.filter(F.section == "audit"))
async def audit_section(call: CallbackQuery, bundle):
    entries = await audit.tail(bundle.session, limit=15)
    lines = ["<b>📝 Últimas acciones (auditoría)</b>\n"]
    for e in entries:
        actor = f"{e.actor_type}:{e.actor_id or '-'}"
        lines.append(
            f"• <code>{e.created_at:%m-%d %H:%M}</code> {esc(actor)} {esc(e.action)} "
            f"{esc(e.entity_type or '')}{esc(e.entity_id or '')}"
        )
    lines.append("\n⬅️ Usa el panel para volver.")
    await safe_edit(call.message, "\n".join(lines), reply_markup=None)
    await call.answer()
