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
from app.bot.utils import STATUS_LABELS, esc, safe_edit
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


async def _render_catalog(call: CallbackQuery, bundle) -> None:
    """Pinta la vista principal del catálogo. No responde el callback:
    cada handler responde exactamente una vez (v1.1: las recursiones de
    1.0.x respondían dos veces y Telegram rechazaba la segunda con
    QUERY_ID_INVALID, disparando además el manejador de errores)."""
    products = await bundle.catalog.all_products(limit=12)
    lines = ["<b>🗂 Catálogo</b> (primeros 12)", ""]
    rows = []
    for p in products:
        mark = "✅" if p.enabled else "❌"
        avail = "" if p.available else " · sin stock en proveedor"
        lines.append(
            f"{mark} <b>#{p.id}</b> {esc(p.name or p.provider_product_id)}\n"
            f"    {esc(p.category)} · costo {fmt_usd(p.cost_cents)}/{esc(p.unit)}{avail}"
        )
        rows.append([
            btn("⏸ Deshabilitar" if p.enabled else "▶ Habilitar",
                AdminCB(section="catalog", action="toggle", arg=str(p.id)).pack()),
            btn("🧮 Recargo", AdminCB(section="catalog", action="markup", arg=str(p.id)).pack()),
        ])
    lines.append("\n<i>El recargo se aplica sobre el costo; «quitar» hereda del global.</i>")
    rows.append([btn("🔄 Sincronizar con HProxy", AdminCB(section="catalog", action="sync").pack())])
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))


@router.callback_query(AdminCB.filter(F.section == "catalog"))
async def catalog_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    if action == "toggle":
        pid = int(callback_data.arg)
        product = await bundle.catalog.get(pid)
        if product:
            await bundle.catalog.set_enabled(pid, not product.enabled, actor_id=call.from_user.id)
        await call.answer("Actualizado")
        await _render_catalog(call, bundle)
        return
    if action == "markup":
        pid = int(callback_data.arg)
        await state.update_data(intent=f"product_markup:{pid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(
            call.message,
            f"Envía el recargo % para el producto #{pid} (o «quitar» para heredar):",
            reply_markup=_cancel_kb(),
        )
        await call.answer()
        return
    if action == "sync":
        result = await bundle.catalog.sync_catalog(bundle.hproxy, actor_id=call.from_user.id)
        await call.answer("Sincronizado" if result.get("ok") else "Fallo de sincronización", show_alert=True)
        await _render_catalog(call, bundle)
        return

    await state.clear()
    await _render_catalog(call, bundle)
    await call.answer()


# ---------------------------------------------------------------- clientes


async def _render_client_view(call: CallbackQuery, bundle, uid: int) -> None:
    """Pinta la ficha de un cliente (sin responder el callback)."""
    target = await bundle.session.get(User, uid)
    if target is None:
        return
    stats = await users_service.user_stats(bundle.session, target)
    text = (
        f"<b>👤 Cliente</b>\n\n"
        f"· Telegram: <code>{target.telegram_id}</code> @{esc(target.username or '')}\n"
        f"· Estado: <b>{'✅ activo' if target.status == 'active' else '⛔ suspendido'}</b>\n"
        f"· Motivo suspensión: {esc(target.suspension_reason or '—')}\n"
        f"· Pedidos: {stats['total_orders']} ({stats['completed_orders']} completados)\n"
        f"· Total gastado: {fmt_usd(stats['total_spent_cents'])}"
    )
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
    if action == "order":
        oid = int(callback_data.arg)
        order = await bundle.session.get(Order, oid)
        if order is None:
            await call.answer("No encontrado", show_alert=True)
            return
        target = await bundle.session.get(User, order.user_id)
        text = (
            "<b>🔍 Pedido en revisión</b>\n\n"
            f"· Estado: {STATUS_LABELS.get(order.status, order.status)}\n"
            f"· Número: <code>{esc(order.number)}</code>\n"
            f"· Cliente: <code>{target.telegram_id if target else order.user_id}</code>\n"
            f"· Producto: {esc(order.provider_product_id)} × {order.quantity}\n"
            f"· Total: {fmt_usd(order.total_cents)} · Costo cotizado: {fmt_usd(order.cost_quote_cents)}\n"
            f"· Motivo: {esc(order.review_reason or '—')}\n"
            f"· Idempotencia: <code>{esc(order.idempotency_key or '')}</code>"
        )
        rows = []
        if order.status == "review":
            rows.append([btn("🔁 Reintentar aprovisionamiento", AdminCB(section="incidents", action="retry", arg=str(oid)).pack())])
            rows.append([btn("↩️ Reembolsar", AdminCB(section="incidents", action="refund", arg=str(oid)).pack())])
        rows.append([btn("‹ Incidencias", AdminCB(section="incidents").pack())])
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
            f"<b>🛟 Ticket #{ticket.id}</b> · {esc(ticket.status)}\n\n"
            f"De: <code>{target.telegram_id if target else ticket.user_id}</code>\n"
            f"Asunto: <b>{esc(ticket.subject)}</b>\n"
            "\n"
            f"{esc(ticket.message[:800])}"
        )
        rows = [[btn("✏️ Responder", AdminCB(section="incidents", action="reply", arg=str(tid)).pack())]]
        if ticket.status != "closed":
            rows.append([btn("⏹ Cerrar", AdminCB(section="incidents", action="close", arg=str(tid)).pack())])
        rows.append([btn("‹ Incidencias", AdminCB(section="incidents").pack())])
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
        text = (
            f"<b>🚨 Reporte de abuso #{report.id}</b> · {esc(report.status)}\n\n"
            f"· Categoría: {esc(report.category)}\n"
            f"· Detalles: {esc(report.details[:600])}"
        )
        rows = []
        if report.subject_user_id:
            rows.append([btn("⛔ Suspender al implicado",
                             AdminCB(section="clients", action="suspend", arg=str(report.subject_user_id)).pack())])
        rows.append([btn("✅ Resolver", AdminCB(section="incidents", action="resolve", arg=str(rid)).pack())])
        rows.append([btn("‹ Incidencias", AdminCB(section="incidents").pack())])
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

    # Vista principal
    await state.clear()
    await _render_incidents(call, bundle)
    await call.answer()


async def _render_incidents(call: CallbackQuery, bundle) -> None:
    """Pinta la vista principal de incidencias (sin responder el callback)."""
    reviews = await bundle.orders.by_status("review", limit=5)
    tickets = await support_service.open_tickets(bundle.session, limit=5)
    reports = await abuse_service.open_reports(bundle.session, limit=5)
    lines = ["<b>🚨 Incidencias</b>", ""]
    rows = []
    lines.append(f"<b>Pedidos en revisión</b> · {len(reviews)}")
    for o in reviews:
        rows.append([btn(f"Ver pedido {esc(o.number)}", AdminCB(section="incidents", action="order", arg=str(o.id)).pack())])
    lines.append(f"<b>Tickets abiertos</b> · {len(tickets)}")
    for t in tickets:
        rows.append([btn(f"Ticket #{t.id} · {esc(t.subject[:24])}", AdminCB(section="incidents", action="ticket", arg=str(t.id)).pack())])
    lines.append(f"<b>Reportes de abuso</b> · {len(reports)}")
    for r in reports:
        rows.append([btn(f"Reporte #{r.id} ({esc(r.category)})", AdminCB(section="incidents", action="abuse", arg=str(r.id)).pack())])
    if not (reviews or tickets or reports):
        lines.append("\n✅ Sin incidencias abiertas.")
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))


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
    text = (
        "<b>🔧 Mantenimiento</b>\n\n"
        "<b>Comercio</b>\n"
        f"· Aprovisionamiento real (LIVE_ORDERS): <b>{'✅ ON' if live else '⛔ OFF'}</b>\n"
        "\n<b>Proveedor</b>\n"
        f"· Balance: {balance_label}\n"
        f"· Umbral de alerta: {fmt_usd(threshold)}\n"
        f"· Modo proveedor: <b>{'SIMULADO (catálogo DEMO — no apto para venta real)' if mock_provider else 'live (comercial)'}</b>\n"
        "\n<b>Pasarela</b>\n"
        f"· Entorno NOWPayments: <b>{esc(bundle.settings.nowpayments_environment)}</b>"
        f" ({esc(bundle.settings.nowpayments_base_url)})\n"
        f"· Tolerancia de precio: {bundle.settings.price_drift_tolerance_percent}%"
    )
    rows = [
        [btn("🔁 Aprovisionamiento: " + ("ON → OFF" if live else "OFF → ON"),
             AdminCB(section="maintenance", action="toggle_live").pack())],
        [btn("🔐 Probar credenciales", AdminCB(section="maintenance", action="test_auth").pack())],
        [btn("🔄 Sincronizar catálogo", AdminCB(section="maintenance", action="sync_catalog").pack())],
        [btn("💵 Balance manual", AdminCB(section="maintenance", action="set_balance").pack()),
         btn("🔔 Umbral saldo", AdminCB(section="maintenance", action="set_min_balance").pack())],
        [btn("‹ Panel", AdminCB(section="dash").pack())],
    ]
    await safe_edit(call.message, text, kb(rows))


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
