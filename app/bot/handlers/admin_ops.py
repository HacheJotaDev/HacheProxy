"""Operaciones del panel: catálogo, clientes, incidencias, mantenimiento,
exportación y auditoría. Todo protegido por AdminFilter (aplicado igual que en
admin.py), y toda acción queda en audit_logs.

v1.1 (auditoría):
- BUG-101/102 (críticos): «Recargo de producto» y «Suspender cliente» usaban
  `state` sin declararlo en la firma del handler → NameError en producción.
  Ahora los handlers declaran `state: FSMContext` y aiogram lo inyecta.
- Las vistas principales limpian el estado FSM (un admin a mitad de una
  entrada que navegara dejaba el flujo colgado).
- Incidencias: ver un ticket ya no fuerza el modo respuesta; hay botones
  explícitos (Responder / Cerrar) y las acciones críticas Reintentar /
  Reembolsar van en filas separadas.
- Auditoría y demás secciones tienen botón de retorno al panel (antes la
  única salida era que existiera un mensaje anterior en el chat).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery

from app.bot.keyboards import AdminCB, kb, btn
from app.bot.middlewares import AdminFilter
from app.bot.states import AdminStates
from app.bot.utils import SEP, STATUS_LABELS, box, esc, safe_edit
from app.db.models import AbuseReport, Order, SupportTicket, User
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services import abuse as abuse_service
from app.services import audit, support as support_service
from app.services import users as users_service
from app.services.reports import export_ledger_csv, export_orders_csv, export_payments_csv

logger = get_logger(__name__)

router = Router(name="admin_ops")
router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())


def _cancel_kb():
    return kb([[btn("✕ Cancelar", AdminCB(section="dash").pack())]])


# ---------------------------------------------------------------- catálogo


CATALOG_PAGE_SIZE = 8


async def _render_catalog(call: CallbackQuery, bundle, page: int = 0, show_retired: bool = False) -> None:
    """Pinta el catálogo administrativo paginado (v1.4.0, BUG-03).

    Antes solo se veían «los primeros 12» y los demo retirados seguían en la
    lista. Ahora: paginación con TOTAL real, «retired» oculto por defecto
    (toggle) y costes tri-state — nunca $0.00: «Precio pendiente de verificar».
    No responde el callback (cada handler responde exactamente una vez).
    """
    products, total, total_pages = await bundle.catalog.admin_catalog_page(
        page, CATALOG_PAGE_SIZE, include_retired=show_retired
    )
    title = "<b>🗂 Catálogo retirado</b>" if show_retired else "<b>🗂 Catálogo</b>"
    lines = [f"{title} — {total} productos (página {page + 1}/{total_pages})", ""]
    rows = []
    for p in products:
        mark = "✅" if p.enabled else "❌"
        state_badge = {"active": "", "parked": " · APARCADO", "retired": " · RETIRADO"}.get(
            p.state or "active", f" · {p.state}"
        )
        # v1.6.4: MI costo (lo que me cuesta) y MI precio de venta — el
        # directo del dueño o el automático del recargo vigente, SIEMPRE
        # recalculado en el render (rotativo). El precio público del
        # proveedor vive en el Informe de costos.
        sell = await bundle.pricing.unit_price_cents(p)
        if p.cost_cents is None:
            cost_label = "Costo pendiente de verificar"
        else:
            cost_label = f"Costo {fmt_usd(p.cost_cents)}/{esc(p.unit)}"
        if sell is None:
            sell_label = "Venta — (sin precio)"
        else:
            origin = "tu precio" if p.price_override_cents is not None else "auto"
            warn = " ⚠️ por debajo del costo" if p.cost_cents and sell < p.cost_cents else ""
            sell_label = f"Venta {fmt_usd(sell)}/{esc(p.unit)} ({origin}){warn}"
        avail = "" if p.available else " · sin disponibilidad en proveedor"
        lines.append(
            f"{mark} <b>#{p.id}</b> {esc(p.name or p.provider_product_id)}\n"
            f"    · {cost_label} · {sell_label}{avail}{state_badge}"
        )
        rows.append([
            btn("⏸ Deshabilitar" if p.enabled else "▶ Habilitar",
                AdminCB(section="catalog", action="toggle", arg=str(p.id)).pack()),
            btn("💰 Precio", AdminCB(section="catalog", action="price", arg=str(p.id)).pack()),
        ])
    if not products:
        lines.append("· Sin productos que mostrar.")
    lines.append("\n<i>«💰 Precio» fija tu precio de venta directo por unidad "
    "(exacto); «quitar» vuelve al automático (costo + recargo global).</i>")
    nav = []
    if total_pages > 1:
        # La vista de retirados usa su propia acción (CallbackData de aiogram
        # prohíbe «:» en los valores: no se puede codificar «N:r» en arg).
        page_action = "page_r" if show_retired else "page"
        if page > 0:
            nav.append(btn("‹ Anterior", AdminCB(section="catalog", action=page_action, arg=str(page - 1)).pack()))
        nav.append(btn(f" pág {page + 1}/{total_pages} ", "noop"))
        if page < total_pages - 1:
            nav.append(btn("Siguiente ›", AdminCB(section="catalog", action=page_action, arg=str(page + 1)).pack()))
        rows.append(nav)
    rows.append([
        btn("💰 Informe de costos", AdminCB(section="catalog", action="costs").pack()),
        btn("💵 Verificar costes", AdminCB(section="catalog", action="verify_costs").pack()),
    ])
    rows.append([
        btn("🙈 Ocultar retirados" if show_retired else "👁 Ver retirados",
             AdminCB(section="catalog", action="retired", arg="0" if show_retired else "1").pack()),
        btn("🔄 Sincronizar", AdminCB(section="catalog", action="sync").pack()),
    ])
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))


async def _send_costs_report(call: CallbackQuery, bundle, actor_id: int) -> None:
    """Informe COMPLETO de costos comerciales (v1.4.0, BUG-02).

    Solo lectura (GET /price + /price-list + datos sincronizados): producto,
    identificador, unidad, coste de revendedor (yourCostCents), precio público
    del proveedor (listCents), cantidades y disponibilidad; variaciones por
    país/periodo cuando el producto se vende por dirección. Lo no verificado
    se muestra como «pendiente» con su error: NADA se estima ni se inventa.
    """
    report = await bundle.catalog.costs_report(bundle.hproxy)
    header = ["<b>💰 Informe de costos comerciales</b> (solo lectura)", ""]
    blocks: list[str] = []
    for r in report:
        b = [f"📦 <b>{esc(r.name or r.provider_product_id)}</b> — <code>{esc(r.provider_product_id)}</code>"]
        allowed = (
            ", ".join(str(q) for q in r.allowed_quantities) if r.allowed_quantities else "libres"
        )
        b.append(
            f"   Unidad: {esc(r.unit)} · Mín {r.min_quantity}"
            + (f" · Máx {r.max_quantity}" if r.max_quantity else "")
            + f" · Cantidades: {allowed}"
        )
        if r.cost_cents is not None:
            b.append(f"   Costo revendedor: <b>{fmt_usd(r.cost_cents)}/{esc(r.unit)}</b>")
        else:
            b.append("   Costo revendedor: <i>pendiente de verificar</i>")
        if r.list_cents is not None:
            b.append(f"   Precio público del proveedor: {fmt_usd(r.list_cents)}/{esc(r.unit)}")
        for ln in r.variations[:6]:
            b.append(
                f"   · {esc(ln.country or '?')}/{ln.period_days or '?'}d: "
                + (f"costo {fmt_usd(ln.your_cost_cents)}" if ln.your_cost_cents is not None else "costo ?")
                + (f" · público {fmt_usd(ln.list_cents)}" if ln.list_cents is not None else "")
                + ("" if ln.available else " · AGOTADO")
            )
        if r.error:
            # v1.4.1: el pendiente lleva SU causa (persistida por producto).
            b.append(f"   ⚠️ Error de verificación: {esc(r.error[:100])}")
        state = r.state or "active"
        avail = "disponible" if r.available else "sin disponibilidad"
        b.append(f"   Estado: {esc(state)} · {avail}")
        blocks.append("\n".join(b))
    if not blocks:
        blocks = ["· Catálogo vacío: sincroniza primero."]

    # Telegram: máx. 4096 caracteres por mensaje → se parte en varios.
    chunks: list[str] = []
    current = header.copy()
    for block in blocks:
        if len("\n\n".join(current)) + len(block) > 3600:
            chunks.append("\n\n".join(current))
            current = []
        current.append(block)
    chunks.append("\n\n".join(current))
    await safe_edit(
        call.message,
        chunks[0],
        kb([
            [btn("🔁 Actualizar", AdminCB(section="catalog", action="costs").pack())],
            [btn("‹ Catálogo", AdminCB(section="catalog").pack())],
        ]),
    )
    for extra in chunks[1:]:
        await call.message.answer(extra)
    logger.info("Informe de costos generado por admin %s", actor_id)


@router.callback_query(AdminCB.filter(F.section == "catalog"))
async def catalog_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    arg = callback_data.arg or ""
    if action == "toggle":
        pid = int(arg)
        product = await bundle.catalog.get(pid)
        if product:
            await bundle.catalog.set_enabled(pid, not product.enabled, actor_id=call.from_user.id)
        await call.answer("Actualizado")
        await _render_catalog(call, bundle, page=0)
        return
    if action == "price":
        # v1.6.4: precio de venta DIRECTO — mi costo y mi precio, sin
        # porcentajes mentales.
        pid = int(arg)
        product = await bundle.catalog.get(pid)
        if product is None:
            await call.answer("No encontrado", show_alert=True)
            return
        if product.cost_cents is None:
            cost_line = "Tu costo: pendiente de verificar"
        else:
            cost_line = f"Tu costo: {fmt_usd(product.cost_cents)}/{esc(product.unit)} (verificado)"
        if product.price_override_cents is not None:
            current_line = (
                f"Precio actual: {fmt_usd(product.price_override_cents)}/{esc(product.unit)} "
                "(tu precio directo)"
            )
        else:
            current_line = "Precio actual: automático (costo + recargo global)"
        await state.update_data(intent=f"product_price:{pid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(
            call.message,
            f"<b>💰 Precio de venta — {esc(product.name or product.provider_product_id)}</b>\n\n"
            f"· {cost_line}\n"
            f"· {current_line}\n\n"
            f"Envía tu precio de venta en USD por {esc(product.unit)} "
            "(ej. <code>0.90</code>) o «quitar» para volver al automático:",
            reply_markup=_cancel_kb(),
        )
        await call.answer()
        return
    if action == "sync":
        result = await bundle.catalog.sync_catalog(bundle.hproxy, actor_id=call.from_user.id)
        await call.answer("Sincronizado" if result.get("ok") else "Fallo de sincronización", show_alert=True)
        await _render_catalog(call, bundle, page=0)
        return
    if action in ("page", "page_r"):
        await call.answer()
        await _render_catalog(
            call, bundle,
            page=int(arg) if arg.isdigit() else 0,
            show_retired=action == "page_r",
        )
        return
    if action == "retired":
        await call.answer()
        await _render_catalog(call, bundle, page=0, show_retired=arg == "1")
        return
    if action == "costs":
        await call.answer("Generando informe (solo lectura)…")
        await _send_costs_report(call, bundle, call.from_user.id)
        return
    if action == "verify_costs":
        # v1.4.0 (BUG-01): verifica cada coste contra el price door oficial
        # (GET /price, solo lectura). Los que fallen quedan «pendiente».
        result = await bundle.catalog.verify_costs(bundle.hproxy, actor_id=call.from_user.id)
        await call.answer(
            f"Verificados: {result['verified']} · Pendientes: {result['pending']} · Fallos: {result['failed']}",
            show_alert=True,
        )
        await _render_catalog(call, bundle, page=0)
        return

    await state.clear()
    await _render_catalog(call, bundle, page=0)
    await call.answer()


# ---------------------------------------------------------------- clientes


async def _render_client_view(call: CallbackQuery, bundle, uid: int) -> None:
    """Pinta la ficha de un cliente (sin responder el callback)."""
    target = await bundle.session.get(User, uid)
    if target is None:
        return
    stats = await users_service.user_stats(bundle.session, target)
    items = [
        f"Telegram: <code>{target.telegram_id}</code> @{esc(target.username or '')}",
        f"Estado: {'✅ activo' if target.status == 'active' else '⛔ suspendido'}",
        f"Pedidos: {stats['total_orders']} ({stats['completed_orders']} completados)",
        f"Total gastado: {fmt_usd(stats['total_spent_cents'])}",
    ]
    if target.status != "active":
        items.append(f"Motivo: {esc(target.suspension_reason or '—')}")
    text = box("👤 Cliente", items)
    rows = []
    if target.status == "active":
        rows.append([btn("⛔ Suspender", AdminCB(section="clients", action="suspend", arg=str(uid)).pack())])
    else:
        rows.append([btn("✅ Reactivar", AdminCB(section="clients", action="unsuspend", arg=str(uid)).pack())])
    rows.append([btn("‹ Clientes", AdminCB(section="clients").pack())])
    await safe_edit(call.message, text, kb(rows))


async def _render_clients_list(call: CallbackQuery, bundle) -> None:
    """Pinta la lista de clientes (sin responder el callback)."""
    users = await users_service.list_users(bundle.session, limit=10)
    lines = ["<b>👥 Últimos clientes</b>", ""]
    rows = []
    for u in users:
        role = "🛠" if u.role == "admin" else "👤"
        mark = "" if u.status == "active" else " · ⛔ suspendido"
        lines.append(f"{role} <code>{u.telegram_id}</code> @{esc(u.username or '')}{mark}")
        rows.append([btn(f"Ver {u.telegram_id}", AdminCB(section="clients", action="view", arg=str(u.id)).pack())])
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))


@router.callback_query(AdminCB.filter(F.section == "clients"))
async def clients_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    if action == "view":
        uid = int(callback_data.arg)
        if await bundle.session.get(User, uid) is None:
            await call.answer("No encontrado", show_alert=True)
            return
        await _render_client_view(call, bundle, uid)
        await call.answer()
        return
    if action == "suspend":
        uid = int(callback_data.arg)
        await state.update_data(intent=f"suspend:{uid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, "Envía el motivo de suspensión:", reply_markup=_cancel_kb())
        await call.answer()
        return
    if action == "unsuspend":
        uid = int(callback_data.arg)
        target = await bundle.session.get(User, uid)
        if target:
            await users_service.unsuspend(bundle.session, target, actor_id=call.from_user.id)
        await call.answer("Reactivado")
        await _render_client_view(call, bundle, uid)
        return

    await state.clear()
    await _render_clients_list(call, bundle)
    await call.answer()


# ---------------------------------------------------------------- incidencias


@router.callback_query(AdminCB.filter(F.section == "incidents"))
async def incidents_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    arg = callback_data.arg or ""
    if action == "order":
        oid = int(callback_data.arg)
        order = await bundle.session.get(Order, oid)
        if order is None:
            await call.answer("No encontrado", show_alert=True)
            return
        target = await bundle.session.get(User, order.user_id)
        text = box("🔍 Pedido en revisión", [
            f"Estado: {STATUS_LABELS.get(order.status, order.status)}",
            f"Número: <code>{esc(order.number)}</code>",
            f"Cliente: <code>{target.telegram_id if target else order.user_id}</code>",
            f"Producto: {esc(order.provider_product_id)} × {order.quantity}",
            f"Total: {fmt_usd(order.total_cents)} · Costo: {fmt_usd(order.cost_quote_cents)}",
            f"Motivo: {esc(order.review_reason or '—')}",
        ])
        rows = []
        if order.status == "review":
            rows.append([btn("🔁 Reintentar aprovisionamiento", AdminCB(section="incidents", action="retry", arg=str(oid)).pack())])
            rows.append([btn("↩️ Reembolsar", AdminCB(section="incidents", action="refund", arg=str(oid)).pack())])
        rows.append([btn("‹ Alertas", AdminCB(section="incidents").pack())])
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
        await _render_incidents(call, bundle)
        return
    if action == "ticket":
        tid = int(callback_data.arg)
        ticket = await bundle.session.get(SupportTicket, tid)
        if ticket is None:
            await call.answer("No encontrado", show_alert=True)
            return
        target = await bundle.session.get(User, ticket.user_id)
        text = (
            box(f"🛟 Ticket #{ticket.id}", [
                f"Estado: {esc(ticket.status)}",
                f"De: <code>{target.telegram_id if target else ticket.user_id}</code>",
                f"Asunto: <b>{esc(ticket.subject)}</b>",
            ])
            + f"\n\n{esc(ticket.message[:800])}"
        )
        rows = [[btn("✏️ Responder", AdminCB(section="incidents", action="reply", arg=str(tid)).pack())]]
        if ticket.status != "closed":
            rows.append([btn("⏹ Cerrar", AdminCB(section="incidents", action="close", arg=str(tid)).pack())])
        rows.append([btn("‹ Alertas", AdminCB(section="incidents").pack())])
        await safe_edit(call.message, text, kb(rows))
        await call.answer()
        return
    if action == "reply":
        tid = int(callback_data.arg)
        ticket = await bundle.session.get(SupportTicket, tid)
        if ticket is None:
            await call.answer("No encontrado", show_alert=True)
            return
        target = await bundle.session.get(User, ticket.user_id)
        await state.update_data(intent=f"ticket_reply:{tid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(
            call.message,
            f"<b>🛟 Ticket #{ticket.id}</b> de <code>{target.telegram_id if target else ticket.user_id}</code>\n\n"
            "✏️ Envía tu respuesta:",
            reply_markup=_cancel_kb(),
        )
        await call.answer()
        return
    if action == "close":
        tid = int(callback_data.arg)
        await support_service.close_ticket(bundle.session, tid, call.from_user.id)
        await call.answer("Ticket cerrado")
        await _render_incidents(call, bundle)
        return
    if action == "abuse":
        rid = int(callback_data.arg)
        report = await bundle.session.get(AbuseReport, rid)
        if report is None:
            await call.answer("No encontrado", show_alert=True)
            return
        text = box(f"🚩 Reporte de abuso #{report.id}", [
            f"Estado: {esc(report.status)}",
            f"Categoría: {esc(report.category)}",
        ]) + f"\n\n{esc(report.details[:600])}"
        rows = []
        if report.subject_user_id:
            rows.append([btn("⛔ Suspender al implicado",
                             AdminCB(section="clients", action="suspend", arg=str(report.subject_user_id)).pack())])
        rows.append([btn("✅ Resolver", AdminCB(section="incidents", action="resolve", arg=str(rid)).pack())])
        rows.append([btn("‹ Alertas", AdminCB(section="incidents").pack())])
        await safe_edit(call.message, text, kb(rows))
        await call.answer()
        return
    if action == "resolve":
        rid = int(callback_data.arg)
        report = await bundle.session.get(AbuseReport, rid)
        if report is None:
            await call.answer("No encontrado", show_alert=True)
            return
        await state.update_data(intent=f"abuse_resolve:{rid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, "✏️ Envía la resolución del reporte:", reply_markup=_cancel_kb())
        await call.answer()
        return

    if action == "cancel_obsolete":
        # v1.4.0 (BUG-06): cancelación auditada de un pedido awaiting_payment
        # obsoleto (sin pago verificado). Jamás se cancelan pagos válidos ni
        # se borra registro financiero: solo el pedido pendiente residual.
        oid = int(arg)
        order = await bundle.session.get(Order, oid)
        if order is None or order.status != "awaiting_payment":
            await call.answer("El pedido no está pendiente de pago", show_alert=True)
            return
        ok = await bundle.orders.cancel_pending(
            order,
            "Cancelado por administración: pedido obsoleto sin pago verificado.",
            actor="admin",
        )
        await audit.log(
            bundle.session, "order.obsolete_cleanup",
            actor_type="admin", actor_id=call.from_user.id, entity_type="order", entity_id=order.id,
            data={"number": order.number, "manual": True},
        )
        await bundle.session.commit()
        await call.answer("Cancelado" if ok else "Ya no estaba pendiente", show_alert=True)
        await _render_incidents(call, bundle)
        return

    # Vista principal
    await state.clear()
    await _render_incidents(call, bundle)
    await call.answer()


@router.callback_query(F.data == "noop")
async def _noop(call: CallbackQuery):
    """Botón informativo (indicador de página): se responde sin acción."""
    await call.answer()


async def _render_incidents(call: CallbackQuery, bundle) -> None:
    """Pinta la vista principal de incidencias (sin responder el callback).

    v1.4.0 (BUG-06): incluye pedidos awaiting_payment antiguos con limpieza
    administrativa auditada (solo pedidos sin pago verificado).
    """
    reviews = await bundle.orders.by_status("review", limit=5)
    stale = await bundle.orders.stale_awaiting_payment(older_than_hours=2, limit=10)
    tickets = await support_service.open_tickets(bundle.session, limit=5)
    reports = await abuse_service.open_reports(bundle.session, limit=5)
    # v1.6.3: tarjeta-resumen de las cuatro colas; el prefijo del botón
    # distingue la cola de un vistazo.
    lines = box("🚨 Alertas", [
        f"Pedidos en revisión: {len(reviews)}",
        f"Tickets abiertos: {len(tickets)}",
        f"Reportes de abuso: {len(reports)}",
        f"Pagos antiguos sin confirmar: {len(stale)}",
    ])
    rows = []
    for o in reviews:
        rows.append([btn(f"🔍 Pedido {esc(o.number)}", AdminCB(section="incidents", action="order", arg=str(o.id)).pack())])
    for t in tickets:
        rows.append([btn(f"🛟 Ticket #{t.id} · {esc(t.subject[:24])}", AdminCB(section="incidents", action="ticket", arg=str(t.id)).pack())])
    for r in reports:
        rows.append([btn(f"🚩 Reporte #{r.id} ({esc(r.category)})", AdminCB(section="incidents", action="abuse", arg=str(r.id)).pack())])
    # v1.4.0: pedidos antiguos pendientes de pago (residuales de pruebas):
    # nunca se tocan pagos válidos — solo awaiting_payment sin pago verificado.
    for o in stale:
        rows.append([btn(
            f"🧹 Cancelar obsoleto {esc(o.number)}",
            AdminCB(section="incidents", action="cancel_obsolete", arg=str(o.id)).pack(),
        )])
    if not (reviews or tickets or reports or stale):
        lines += "\n\n✅ Todo en orden."
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, lines, kb(rows))


# ---------------------------------------------------------------- mantenimiento


@router.callback_query(AdminCB.filter(F.section == "maintenance"))
async def maintenance_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    if action == "toggle_live":
        current = await bundle.settings_svc.get_live_orders_enabled()
        new_value = not current
        if new_value and bundle.settings.is_production:
            # v1.2.0 — pre-vuelo comercial de SOLO LECTURA antes de activar el
            # gate en producción: pasarela autenticada (ruta oficial), clave
            # del proveedor verificada en vivo y modo live. Sin las tres, no se
            # activa: impedir operaciones con credenciales/integraciones sin
            # validar manda sobre la comodidad del interruptor.
            blockers: list[str] = []
            gw = await bundle.payments.verify_gateway_auth()
            if not gw["ok"]:
                blockers.append(
                    f"Pasarela NOWPayments: HTTP {gw.get('http_status')} contra el entorno "
                    f"«{gw['environment']}»" + (f" — {gw['recommendation']}" if gw.get("recommendation") else "")
                )
            if bundle.settings.hproxy_api_mode != "live" or not bundle.settings.hproxy_api_key:
                blockers.append("Proveedor HProxy en modo simulado o sin clave (HPROXY_API_MODE/HPROXY_API_KEY)")
            else:
                try:
                    await bundle.hproxy.get_me()
                except Exception as exc:  # noqa: BLE001
                    blockers.append(f"Clave de HProxy sin respuesta válida (GET /me): {str(exc)[:120]}")
            if blockers:
                await call.answer(
                    "⛔ Pre-vuelo fallido: no se activó el gate. Revisa «Probar credenciales».",
                    show_alert=True,
                )
                await safe_edit(
                    call.message,
                    "<b>⛔ Pre-vuelo comercial fallido — el gate NO se activó</b>\n\n"
                    + "\n".join(f"· ❗ {esc(b)}" for b in blockers)
                    + "\n\nVerifícalo con «🔐 Probar credenciales» y vuelve a intentarlo. "
                    "Todo lo anterior son consultas de solo lectura.",
                    reply_markup=kb([
                        [btn("🔐 Probar credenciales", AdminCB(section="maintenance", action="test_auth").pack())],
                        [btn("‹ Mantenimiento", AdminCB(section="maintenance").pack())],
                        [btn("‹ Panel", AdminCB(section="dash").pack())],
                    ]),
                )
                return
        await bundle.settings_svc.set("live_orders_enabled", new_value, updated_by=call.from_user.id)
        await audit.log(bundle.session, "setting.live_orders", actor_type="admin",
                        actor_id=call.from_user.id, entity_type="setting", data={"value": new_value})
        if new_value and not bundle.settings.is_production:
            # v1.1.1: avisar si el gate real se activa apoyado en simulaciones
            # (la puerta comercial bloqueará las ventas en producción).
            missing = []
            if bundle.settings.hproxy_api_mode != "live" or not bundle.settings.hproxy_api_key:
                missing.append("proveedor HProxy en modo simulado")
            if not bundle.settings.nowpayments_api_key:
                missing.append("sin NOWPAYMENTS_API_KEY")
            if missing:
                await call.answer(
                    "⚠️ Gate ON, pero: " + ", ".join(missing)
                    + ". En producción la puerta comercial bloqueará las ventas.",
                    show_alert=True,
                )
                await _render_maintenance(call, bundle)
                return
        await call.answer(f"Aprovisionamiento real: {'ON' if new_value else 'OFF'}", show_alert=True)
        await _render_maintenance(call, bundle)
        return
    if action == "sync_catalog":
        result = await bundle.catalog.sync_catalog(bundle.hproxy, actor_id=call.from_user.id)
        await call.answer("Sincronizado" if result.get("ok") else "Fallo", show_alert=True)
        await _render_maintenance(call, bundle)
        return
    if action == "coins":
        await call.answer("Consultando (solo lectura)…")
        await _render_coins(call, bundle)
        return
    if action == "set_balance":
        await state.update_data(intent="provider_balance")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, "Envía el balance manual del proveedor en USD:", reply_markup=_cancel_kb())
        await call.answer()
        return
    if action == "set_min_balance":
        await state.update_data(intent="min_balance")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, "Envía el umbral de alerta de saldo en USD:", reply_markup=_cancel_kb())
        await call.answer()
        return
    if action == "test_auth":
        # v1.2.0: validación de credenciales de SOLO LECTURA, corregida.
        # - NOWPayments contra la ruta oficial /merchant/coins (la anterior
        #   /merchant/crypto-currencies respondía 404 «Endpoint not found»)
        #   y, con clave real, SONDEO TAMBIÉN el otro entorno con la misma
        #   clave: un 403 queda diagnosticado con recomendación concreta.
        # - HProxy con GET /me (comprobación canónica de clave según la spec
        #   oficial) + saldo; si hay clave real aunque el modo sea mock, se
        #   prueba LA CLAVE REAL en vivo (solo lectura).
        # Nunca se muestran los valores de las claves.
        result = await bundle.payments.verify_gateway_auth()
        if result["ok"]:
            gateway_lines = ["· Resultado: <b>✅ autenticación correcta</b>"]
        elif result["status"] == "auth_error":
            gateway_lines = [f"· Resultado: <b>⛔ rechazada (HTTP {result['http_status']})</b>"]
        else:
            gateway_lines = ["· Resultado: <b>⚠️ sin respuesta válida</b>"]
        gateway_lines += [
            f"· Entorno configurado: <b>{esc(result['environment'])}</b> ({esc(result['base_url'])})",
            "· Clave API: configurada (el valor nunca se muestra)",
        ]
        if result.get("mock"):
            gateway_lines.append("· Modo: <i>pasarela SIMULADA (mock)</i>")
        elif result.get("alt_ok") is not None:
            alt_label = "✅ funciona" if result["alt_ok"] else "⛔ no funciona"
            gateway_lines.append(
                f"· Sondeo del otro entorno ({esc(result['alt_environment'])}): {alt_label}"
                f" (HTTP {result.get('alt_http_status')})"
            )
        provider_lines: list[str] = []
        hproxy_mode = bundle.settings.hproxy_api_mode
        hproxy_key = bundle.settings.hproxy_api_key
        if hproxy_key:
            # Clave real: se comprueba EN VIVO (solo lectura) aunque el modo
            # activo sea mock. GET /me + GET /wallet oficiales.
            from app.integrations.hproxy import HProxyClient

            try:
                probe = HProxyClient(hproxy_key, bundle.settings.hproxy_api_base_url)
                try:
                    me = await probe.get_me()
                    balance = await probe.reseller_balance()
                    scopes = ", ".join(esc(s) for s in me.scopes) or "—"
                    need = {"buy", "act_as_reseller_customer"}
                    missing = need - set(me.scopes)
                    scopes_state = "✅ completos" if not missing else (
                        f"⚠️ faltan: {', '.join(sorted(missing))}"
                    )
                    provider_lines = [
                        "· Resultado: <b>✅ clave real verificada en vivo (GET /me)</b>",
                        f"· Scopes: {scopes} — {scopes_state}",
                        f"· Saldo COMERCIAL consultado: {fmt_usd(balance.balance_cents)}",
                        f"· Modo activo: {esc(hproxy_mode)}"
                        + (" (SIMULADO: el saldo activo del panel es el simulado)" if hproxy_mode == "mock" else " (comercial)"),
                    ]
                finally:
                    await probe.aclose()
            except Exception as exc:  # noqa: BLE001 — diagnóstico, no flujo
                provider_lines = [
                    f"· Resultado: <b>⛔ clave real sin respuesta válida</b> ({esc(str(exc)[:140])})",
                    f"· Modo activo: {esc(hproxy_mode)}",
                ]
        else:
            provider_lines = [
                "· Resultado: <i>sin clave real configurada (HPROXY_API_KEY vacía)</i>",
                f"· Modo activo: {esc(hproxy_mode)}",
            ]
        hint = ""
        if not result["ok"] and result["hint"]:
            hint = "\n\n❗ " + esc(result["hint"])
        recommendation = ""
        if result.get("recommendation"):
            recommendation = "\n\n🛠️ " + esc(result["recommendation"])
        text = (
            "<b>🔐 Prueba de credenciales (solo lectura)</b>\n\n"
            "<b>Pasarela NOWPayments</b>\n" + "\n".join(gateway_lines)
            + "\n\n<b>Proveedor HProxy</b>\n" + "\n".join(provider_lines)
            + hint
            + recommendation
            + "\n\n<i>Solo consultas GET autenticadas: no se crea ninguna factura, "
            "pago ni pedido.</i>"
        )
        rows = [
            [btn("🔁 Repetir prueba", AdminCB(section="maintenance", action="test_auth").pack())],
            [btn("‹ Mantenimiento", AdminCB(section="maintenance").pack())],
            [btn("‹ Panel", AdminCB(section="dash").pack())],
        ]
        await safe_edit(call.message, text, kb(rows))
        await call.answer()
        return

    await state.clear()
    await _render_maintenance(call, bundle)
    await call.answer()


async def _render_maintenance(call: CallbackQuery, bundle) -> None:
    """Pinta la vista de mantenimiento (sin responder el callback)."""
    live = await bundle.settings_svc.get_live_orders_enabled()
    balance = await bundle.settings_svc.get_provider_balance_cents()
    threshold = await bundle.settings_svc.get_provider_min_balance_cents()
    mock_provider = bundle.settings.hproxy_api_mode == "mock"
    balance_label = (
        f"{fmt_usd(balance) if balance is not None else '—'} (SIMULADO — proveedor mock)"
        if mock_provider
        else f"{fmt_usd(balance) if balance is not None else '—'} (comercial)"
    )
    counts = await bundle.catalog.counts()
    # v1.6.3: tarjeta única; la sincronización del catálogo vive SOLO en
    # Catálogo (antes estaba duplicada aquí).
    text = (
        box("🔧 Mantenimiento", [
            f"Aprovisionamiento real (LIVE_ORDERS): {'✅ ON' if live else '⛔ OFF'}",
            f"Balance: {balance_label}",
            f"Umbral de alerta: {fmt_usd(threshold)}",
            f"Modo proveedor: {'SIMULADO (catálogo DEMO — no apto para venta real)' if mock_provider else 'live (comercial)'}",
            f"Productos: {counts['available']} disponibles · {counts['enabled']} a la venta · "
            f"{counts['pending_cost']} por verificar · {counts['retired']} retirados",
        ])
        + f"\n\n{SEP}\n\n"
        f"Pasarela NOWPayments: <b>{esc(bundle.settings.nowpayments_environment)}</b> "
        f"({esc(bundle.settings.nowpayments_base_url)}) · "
        f"Tolerancia de precio: {bundle.settings.price_drift_tolerance_percent}%"
    )
    rows = [
        [btn("🔁 Aprovisionamiento: " + ("ON → OFF" if live else "OFF → ON"),
             AdminCB(section="maintenance", action="toggle_live").pack())],
        [btn("🔐 Probar credenciales", AdminCB(section="maintenance", action="test_auth").pack())],
        [btn("💱 Monedas", AdminCB(section="maintenance", action="coins").pack())],
        [btn("💵 Balance manual", AdminCB(section="maintenance", action="set_balance").pack()),
         btn("🔔 Umbral saldo", AdminCB(section="maintenance", action="set_min_balance").pack())],
        [btn("‹ Panel", AdminCB(section="dash").pack())],
    ]
    await safe_edit(call.message, text, kb(rows))


async def _render_coins(call: CallbackQuery, bundle) -> None:
    """v1.4.0 (BUG-04): diagnóstico de monedas, distinguiendo causas reales.

    Contrasta las tres fuentes oficiales (monedas del comercio con clave,
    monedas generales públicas y monedas habilitadas en esta tienda) y
    distingue una lista VACÍA real de un error HTTP, timeout o fallo de
    interpretación. Solo consultas GET: este bot jamás cambia ajustes de la
    cuenta NOWPayments (compartida con otras tiendas).
    """
    diag = await bundle.payments.diagnose_coins()
    m, pub = diag["merchant"], diag["public"]
    # v1.4.1: con error de lectura (parse/HTTP/red) NO se muestra un recuento
    # — las monedas pueden existir pero no haberse podido leer.
    merchant_line = (
        f"· Monedas del comercio (GET /merchant/coins): <b>{m['count']}</b>"
        + (f" — muestra: {esc(', '.join(m['sample']))}" if m["sample"] else "")
        + (f" · forma de la respuesta: {esc(m['shape'])}" if m.get("shape") else "")
    )
    if m["status"] == "parse_error":
        merchant_line = (
            "· Monedas del comercio (GET /merchant/coins): <b>⛔ ILEGIBLES</b> — la API "
            "respondió, pero la respuesta no se pudo interpretar "
            f"({esc(m['error'])}). No se informa «0 monedas»: puede haberlas."
        )
    elif m["status"] != "ok":
        merchant_line = (
            f"· Monedas del comercio: <b>⛔ {esc(m['status'])}</b> ({esc(m['error'])}) — "
            "recuento desconocido, NO cero."
        )
    pub_line = (
        f"· Monedas generales (GET /currencies, público): {pub['count']} disponibles"
        + (f" — muestra: {esc(', '.join(pub['sample'][:5]))}" if pub["sample"] else "")
        if pub["status"] == "ok"
        else f"· Monedas generales: ⛔ {esc(pub['status'])} ({esc(pub['error'])})"
    )
    store = diag["store"]
    store_line = (
        "· Monedas habilitadas en esta tienda: " + (esc(", ".join(store)) if store else "lista propia vacía (se usan las del comercio)")
    )
    conclusion_map = {
        "ok": "✅ La pasarela reporta monedas del comercio.",
        "empty_merchant_coins": (
            "⛔ La API responde, pero tu comercio NOWPayments tiene <b>0 monedas habilitadas</b>. "
            "Actívalas en el panel de NOWPayments con la cuenta del titular: "
            "<b>Account → Coin settings (Coins)</b>. Este bot NO cambia ese ajuste "
            "(la cuenta es compartida con otras tiendas)."
        ),
        "merchant_coins_parse_error": (
            "⚠️ La API respondió, pero la respuesta no se pudo <b>interpretar</b> "
            "(formato desconocido). <b>NO</b> significa que el comercio tenga 0 monedas: "
            "son ilegibles. Reporta la respuesta cruda (sin claves) para adaptar el parser."
        ),
        "merchant_coins_error": (
            "⚠️ La API general responde, pero la consulta de monedas del comercio "
            f"falló ({esc(m['error'])}): revisa la clave API y su entorno "
            "(401/403 = clave o entorno equivocado)."
        ),
        "api_unreachable": "⛔ La API de NOWPayments no responde (red o HTTP).",
    }
    text = (
        "<b>💱 Monedas de pago (diagnóstico de solo lectura)</b>\n\n"
        f"{merchant_line}\n{pub_line}\n{store_line}\n\n"
        "<b>Conclusión</b>\n" + conclusion_map.get(diag["conclusion"], esc(diag["conclusion"]))
        + "\n\n<i>Solo consultas GET autenticadas: nada se crea ni se modifica "
        "en la cuenta NOWPayments.</i>"
    )
    await safe_edit(
        call.message, text,
        kb([
            [btn("🔁 Repetir diagnóstico", AdminCB(section="maintenance", action="coins").pack())],
            [btn("‹ Mantenimiento", AdminCB(section="maintenance").pack())],
        ]),
    )


# ---------------------------------------------------------------- exportación


@router.callback_query(AdminCB.filter(F.section == "export"))
async def export_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    await state.clear()
    action = callback_data.action or ""
    now = datetime.now(timezone.utc)
    ranges = {"orders7": (7, "orders"), "orders30": (30, "orders"), "ledger30": (30, "ledger"), "payments30": (30, "payments")}
    if action in ranges:
        days, kind = ranges[action]
        start = now - timedelta(days=days)
        session = bundle.session
        if kind == "orders":
            data = await export_orders_csv(session, start, now)
            name = f"hacheproxy_orders_{days}d.csv"
        elif kind == "ledger":
            data = await export_ledger_csv(session, start, now)
            name = f"hacheproxy_ledger_{days}d.csv"
        else:
            data = await export_payments_csv(session, start, now)
            name = f"hacheproxy_payments_{days}d.csv"
        await call.message.answer_document(
            BufferedInputFile(data, filename=name), caption=f"Exportación {kind} ({days} días)"
        )
        await audit.log(bundle.session, "report.exported", actor_type="admin",
                        actor_id=call.from_user.id, entity_type="report", data={"kind": kind, "days": days})
        await call.answer("Enviado")
        return
    rows = [
        [btn("📄 Pedidos 7 días", AdminCB(section="export", action="orders7").pack()),
         btn("📄 Pedidos 30 días", AdminCB(section="export", action="orders30").pack())],
        [btn("📄 Libro contable 30d", AdminCB(section="export", action="ledger30").pack()),
         btn("📄 Pagos 30d", AdminCB(section="export", action="payments30").pack())],
        [btn("‹ Panel", AdminCB(section="dash").pack())],
    ]
    await safe_edit(call.message, "<b>📤 Exportar informes (CSV)</b>", kb(rows))
    await call.answer()


# ---------------------------------------------------------------- auditoría


@router.callback_query(AdminCB.filter(F.section == "audit"))
async def audit_section(call: CallbackQuery, bundle, state: FSMContext):
    await state.clear()
    entries = await audit.tail(bundle.session, limit=15)
    lines = ["<b>📝 Auditoría · últimas acciones</b>", ""]
    for e in entries:
        actor = f"{e.actor_type}:{e.actor_id or '-'}"
        lines.append(
            f"· <code>{e.created_at:%m-%d %H:%M}</code> {esc(actor)} {esc(e.action)} "
            f"{esc(e.entity_type or '')} {esc(e.entity_id or '')}"
        )
    if not entries:
        lines.append("· Sin registros todavía.")
    await safe_edit(
        call.message, "\n".join(lines),
        kb([[btn("‹ Panel", AdminCB(section="dash").pack())]]),
    )
    await call.answer()
