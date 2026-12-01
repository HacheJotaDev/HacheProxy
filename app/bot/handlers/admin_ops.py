"""Operaciones del panel: productos y precios, clientes e incidencias.
Todo protegido por AdminFilter (aplicado igual que en admin.py) y toda
acción queda en audit_logs.

v1.8.0 — PRODUCTOS Y PRECIOS FÁCILES:
- La lista muestra UN botón por producto con su estado y su precio de
  venta («✅ Residential Lite · $1.00/GB»): tocarlo abre la FICHA con
  costo, precio, ganancia por unidad y solo DOS acciones: «💰 Cambiar
  precio» y «⏸ Pausar / ▶ Activar venta».
- Fuera los botones que duplicaban acciones por producto (Deshabilitar y
  Precio × N productos) y las utilidades puntuales: «Informe de costos»,
  «Verificar costes» (lo sigue haciendo la sincronización y el scheduler
  automáticamente) y «Ver retirados».
- Editor de precio simplificado: steppers ±$1.00/±$0.50/±$0.10, presets
  ×2 ×3 ×4, «Automático» y UNA salida («‹ Volver al producto»). Cada
  toque guarda al instante.
- El botón «Credenciales» y su pantalla se eliminaron (petición del
  propietario): el pre-vuelo de «Activar ventas» ya muestra los bloques.

v1.7.0 — PANEL 100% POR BOTONES:
- Suspensión de clientes: MOTIVOS PREDEFINIDOS por botones.
- Tickets: RESPUESTAS RÁPIDAS por botones (+ cerrar sin responder).
- Reportes de abuso: RESOLUCIONES PREDEFINIDAS por botones.
- Reintentar aprovisionamiento re-renderiza las alertas.
- La única entrada FSM del panel es la recuperación de payment_id de
  NOWPayments (dato que solo existe en el panel externo de la pasarela).
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from app.bot.keyboards import (
    ABUSE_RESOLUTIONS,
    SUSPEND_REASONS,
    TICKET_REPLIES,
    AdminCB,
    abuse_resolution_keyboard,
    btn,
    kb,
    product_price_editor_keyboard,
    suspend_reasons_keyboard,
    ticket_replies_keyboard,
)
from app.bot.middlewares import AdminFilter
from app.bot.states import AdminStates
from app.bot.utils import STATUS_LABELS, box, esc, safe_edit
from app.db.models import AbuseReport, Order, SupportTicket, User
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services import abuse as abuse_service
from app.services import audit, support as support_service
from app.services import users as users_service

logger = get_logger(__name__)

router = Router(name="admin_ops")
router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())


def _cancel_kb():
    return kb([[btn("✕ Cancelar", AdminCB(section="dash").pack())]])


# ---------------------------------------------------------------- catálogo


CATALOG_PAGE_SIZE = 8


def _product_list_label(p, sell) -> str:
    """Etiqueta del botón de un producto en la lista (v1.8.0): estado y
    precio de venta en UNA línea; el costo y la ganancia viven en la ficha."""
    name = p.name or p.provider_product_id
    if not p.enabled:
        return f"⛔ {name} · pausado"
    if sell is None:
        return f"⚠️ {name} · sin precio"
    return f"✅ {name} · {fmt_usd(sell)}/{p.unit}"


async def _render_catalog(call: CallbackQuery, bundle, page: int = 0, sync_note: str = "") -> None:
    """Lista de productos (v1.8.0): UN botón por producto con su precio.

    Tocar un producto abre su FICHA (cambiar precio, pausar/activar).
    Solo quedan dos utilidades: «Precio automático» (recargo global) y
    «Sincronizar» (trae el catálogo y re-verifica los costos al instante).
    `sync_note`: resultado de la última sincronización (v1.8.1).
    No responde el callback (cada handler responde exactamente una vez).
    """
    products, total, total_pages = await bundle.catalog.admin_catalog_page(page, CATALOG_PAGE_SIZE)
    lines = [
        f"<b>🛒 Productos y precios</b> — {total} productos",
        "",
        "Toca un producto para poner su precio o pausar su venta:",
    ]
    if sync_note:
        lines += ["", sync_note]
    rows = []
    for p in products:
        sell = await bundle.pricing.unit_price_cents(p)
        rows.append([btn(
            _product_list_label(p, sell),
            AdminCB(section="catalog", action="view", arg=f"{p.id}.{page}").pack(),
        )])
    if not products:
        lines.append("· Sin productos: pulsa «🔄 Sincronizar».")
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("‹ Anterior", AdminCB(section="catalog", action="page", arg=str(page - 1)).pack()))
        nav.append(btn(f" pág {page + 1}/{total_pages} ", "noop"))
        if page < total_pages - 1:
            nav.append(btn("Siguiente ›", AdminCB(section="catalog", action="page", arg=str(page + 1)).pack()))
        rows.append(nav)
    rows.append([
        btn("🧮 Precio automático", AdminCB(section="pricing").pack()),
        btn("🔄 Sincronizar", AdminCB(section="catalog", action="sync", arg=str(page)).pack()),
    ])
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, "\n".join(lines), kb(rows))


async def _render_product_view(call: CallbackQuery, bundle, pid: int, page: int = 0) -> None:
    """Ficha del producto (v1.8.0): estado, costo, precio, ganancia y SOLO
    las dos acciones que tiene sentido hacerle: cambiar el precio y
    pausar/activar su venta."""
    product = await bundle.catalog.get(pid)
    if product is None:
        await call.answer("No encontrado", show_alert=True)
        return
    unit = esc(product.unit)
    name = esc(product.name or product.provider_product_id)
    sell = await bundle.pricing.unit_price_cents(product)
    estado = "✅ En venta" if product.enabled else "⏸ Pausado (los clientes no lo ven)"
    costo = (
        f"Tu costo: {fmt_usd(product.cost_cents)}/{unit}"
        if product.cost_cents is not None
        else "Tu costo: pendiente de verificar (pulsa «🔄 Sincronizar»)"
    )
    if product.price_override_cents is not None:
        precio = f"Precio de venta: {fmt_usd(product.price_override_cents)}/{unit} (lo pusiste tú)"
        base = product.price_override_cents
    elif sell is not None:
        precio = f"Precio de venta: {fmt_usd(sell)}/{unit} (automático)"
        base = sell
    else:
        precio = "Precio de venta: sin precio — revísalo antes de vender"
        base = None
    items = [f"Estado: {estado}", costo, precio]
    if base is not None and product.cost_cents is not None:
        ganancia = base - product.cost_cents
        if ganancia < 0:
            items.append(f"⚠️ Vas PERDIENDO {fmt_usd(-ganancia)} por unidad")
        else:
            items.append(f"Ganancia por unidad: {fmt_usd(ganancia)}")
    if not product.available:
        items.append("⚠️ Sin disponibilidad en el proveedor")
    text = box(f"💼 {name}", items)
    rows = [
        [btn("💰 Cambiar precio", AdminCB(section="catalog", action="price", arg=f"{pid}.{page}").pack())],
        [btn(
            "⏸ Pausar venta" if product.enabled else "▶ Activar venta",
            AdminCB(section="catalog", action="toggle", arg=f"{pid}.{page}").pack(),
        )],
        [btn("‹ Productos", AdminCB(section="catalog", action="page", arg=str(page)).pack()),
         btn("‹ Panel", AdminCB(section="dash").pack())],
    ]
    await safe_edit(call.message, text, kb(rows))


@router.callback_query(AdminCB.filter(F.section == "catalog"))
async def catalog_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    arg = callback_data.arg or ""
    if action == "view":
        # v1.8.0: ficha del producto (el arg lleva "pid.pagina").
        pid_s, sep, page_s = arg.partition(".")
        page = int(page_s) if page_s.isdigit() else 0
        if not pid_s.isdigit():
            await call.answer("No encontrado", show_alert=True)
            return
        await call.answer()
        await _render_product_view(call, bundle, int(pid_s), page)
        return
    if action == "toggle":
        # v1.8.0: el toggle vive en la FICHA: tras cambiar, vuelve a la
        # ficha actualizada (la página viaja en el arg para «‹ Productos»).
        pid_s, _, page_s = arg.partition(".")
        page = int(page_s) if page_s.isdigit() else 0
        if not pid_s.isdigit():
            await call.answer("No encontrado", show_alert=True)
            return
        pid = int(pid_s)
        product = await bundle.catalog.get(pid)
        if product:
            await bundle.catalog.set_enabled(pid, not product.enabled, actor_id=call.from_user.id)
        await call.answer("Actualizado")
        await _render_product_view(call, bundle, pid, page)
        return
    if action == "price":
        # v1.8.0: editor por botones — steppers, presets y automático
        # (el arg lleva "pid.pagina").
        pid_s, _, page_s = arg.partition(".")
        if not pid_s.isdigit():
            await call.answer("No encontrado", show_alert=True)
            return
        page = int(page_s) if page_s.isdigit() else 0
        product = await bundle.catalog.get(int(pid_s))
        if product is None:
            await call.answer("No encontrado", show_alert=True)
            return
        await call.answer()
        await _render_price_editor(call, bundle, product, page)
        return
    if action == "price_adj":
        # Aplica un paso ("m10"/"p50") o un preset ("v90") y guarda al
        # instante; "auto" quita el precio directo (vuelve al recargo).
        # v1.8.0: el arg lleva "pid.pagina.token" para conservar la página.
        pid_s, sep, rest = arg.partition(".")
        page_s, sep2, token = rest.partition(".") if sep else ("", "", "")
        if not sep or not sep2 or not pid_s.isdigit() or not token:
            await call.answer("Precio no válido", show_alert=True)
            return
        page = int(page_s) if page_s.isdigit() else 0
        product = await bundle.catalog.get(int(pid_s))
        if product is None:
            await call.answer("No encontrado", show_alert=True)
            return
        if token == "auto":
            cents = None
            note = "Precio automático (costo + recargo global)"
        else:
            current = product.price_override_cents
            if current is None:
                current = await bundle.pricing.unit_price_cents(product) or 0
            if token.startswith("v") and token[1:].isdigit():
                cents = int(token[1:])
            elif token[0:1] in {"p", "m"} and token[1:].isdigit():
                delta = int(token[1:])
                cents = current + delta if token[0] == "p" else current - delta
            else:
                await call.answer("Precio no válido", show_alert=True)
                return
            cents = max(1, cents)
            note = f"Precio de venta: {fmt_usd(cents)}/{product.unit}"
        await bundle.catalog.set_price_override(int(pid_s), cents, actor_id=call.from_user.id)
        await call.answer("Guardado · " + note)
        await _render_price_editor(call, bundle, product, page)
        return
    if action == "sync":
        # v1.8.1 (BUG-SYNC-3): «Sincronizar» hacía SOLO sync_catalog, que en
        # live no trae costes — la lista quedaba entera «sin precio». Ahora:
        # ack inmediato (la verificación puede tardar unos segundos) →
        # sincroniza → re-verifica costos contra el price door → re-pinta la
        # lista con el resumen real. El callback se responde UNA vez.
        page = int(arg) if arg.isdigit() else 0
        await call.answer("⏳ Sincronizando catálogo y costos…")
        sync_result = await bundle.catalog.sync_catalog(bundle.hproxy, actor_id=call.from_user.id)
        if not sync_result.get("ok"):
            await _render_catalog(
                call, bundle, page=page,
                sync_note=f"⚠️ La sincronización falló: {esc(str(sync_result.get('error') or 'error del proveedor'))[:200]}. Los precios guardados no se tocaron.",
            )
            return
        costs = {"verified": 0, "pending": 0, "failed": 0}
        try:
            costs = await bundle.catalog.verify_costs(bundle.hproxy, actor_id=call.from_user.id)
        except Exception as exc:  # noqa: BLE001 — el catálogo ya quedó sincronizado;
            # un fallo de red en el price door no debe dejar la pantalla muerta.
            logger.warning("Verificación de costos falló tras sincronizar: %s", exc)
            await _render_catalog(
                call, bundle, page=page,
                sync_note="⚠️ El catálogo se sincronizó, pero la verificación de costos "
                          f"falló: {esc(str(exc))[:160]}. Tus precios guardados NO se tocaron; "
                          "reintenta «Sincronizar» en unos minutos.",
            )
            return
        bits = [f"costos verificados: {costs.get('verified', 0)}"]
        if costs.get("pending"):
            bits.append(f"pendientes: {costs['pending']}")
        if costs.get("failed"):
            bits.append(f"fallos: {costs['failed']}")
        # v1.8.2 (BUG-SYNC-4): si el proveedor traía nombres repetidos (p. ej.
        # dos «Mobile Proxies»), la deduplicación los fusiona y se avisa aquí.
        if sync_result.get("fusionados"):
            nombres = ", ".join(sync_result.get("duplicados") or [])
            bits.append(
                f"duplicados fusionados: {sync_result['fusionados']}"
                + (f" ({nombres})" if nombres else "")
            )
        note = (
            f"✅ Sincronizado ahora — catálogo: {sync_result.get('created', 0)} nuevos, "
            f"{sync_result.get('updated', 0)} actualizados · " + " · ".join(bits)
        )
        await _render_catalog(call, bundle, page=page, sync_note=note)
        return
    if action == "page":
        await call.answer()
        await _render_catalog(call, bundle, page=int(arg) if arg.isdigit() else 0)
        return

    await state.clear()
    await _render_catalog(call, bundle, page=0)
    await call.answer()


# ---------------------------------------------------------------- clientes


async def _render_ticket(call: CallbackQuery, bundle, tid: int) -> None:
    """Detalle de un ticket (v1.7.0: extraído a helper para re-renderizar
    tras enviar una respuesta rápida sin perder el contexto)."""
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


async def _render_price_editor(call: CallbackQuery, bundle, product, page: int = 0) -> None:
    """Editor del precio DIRECTO de venta (v1.8.0): mínimo ruido — costo,
    precio actual y botones. Cada toque guarda y re-renderiza."""
    sell = await bundle.pricing.unit_price_cents(product)
    unit = esc(product.unit)
    if product.cost_cents is None:
        cost_line = "Tu costo: pendiente de verificar"
    else:
        cost_line = f"Tu costo: {fmt_usd(product.cost_cents)}/{unit}"
    if product.price_override_cents is not None:
        current_line = f"Precio actual: {fmt_usd(product.price_override_cents)}/{unit} (tu precio)"
    elif sell is not None:
        current_line = f"Precio actual: {fmt_usd(sell)}/{unit} (automático: costo + recargo)"
    else:
        current_line = "Precio actual: sin precio (producto no cotizable)"
    text = (
        box(f"💰 Precio de venta — {esc(product.name or product.provider_product_id)}", [
            cost_line,
            current_line,
            "Toca un botón: se guarda al instante.",
        ])
        + "\n\n<i>Presets ×2 ×3 ×4 = tu costo multiplicado. «Automático» quita "
        "tu precio y vuelve a costo + recargo global.</i>"
    )
    await safe_edit(
        call.message,
        text,
        product_price_editor_keyboard(
            product,
            product.price_override_cents if product.price_override_cents is not None else sell,
            page,
        ),
    )


async def _render_client_view(call: CallbackQuery, bundle, uid: int) -> None:
    """Pinta la ficha de un cliente (sin responder el callback)."""
    target = await bundle.session.get(User, uid)
    if target is None:
        return
    stats = await users_service.user_stats(bundle.session, target)
    # v1.8.3: solo pedidos reales (los intentos cancelados/fallidos no
    # cuentan) y plural concordado («1 completado» / «2 completados»). Así
    # la ficha cuadra con la línea «Pedidos» del dashboard.
    completados = stats["completed_orders"]
    items = [
        f"Telegram: <code>{target.telegram_id}</code> @{esc(target.username or '')}",
        f"Estado: {'✅ activo' if target.status == 'active' else '⛔ suspendido'}",
        f"Pedidos: {stats['total_orders']} "
        f"({completados} completado{'' if completados == 1 else 's'})",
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
    """Pinta la lista de clientes (sin responder el callback).
    v1.8.3: cada cliente muestra sus pedidos REALES («· 2 pedidos»); los
    que solo abrieron el bot se ven limpios, sin ruido."""
    users = await users_service.list_users(bundle.session, limit=10)
    counts = await users_service.orders_count_by_user(
        bundle.session, [u.id for u in users]
    )
    lines = ["<b>👥 Últimos clientes</b>", ""]
    rows = []
    for u in users:
        role = "🛠" if u.role == "admin" else "👤"
        mark = "" if u.status == "active" else " · ⛔ suspendido"
        n = counts.get(u.id, 0)
        pedidos = f" · {n} pedido{'s' if n != 1 else ''}" if n else ""
        lines.append(f"{role} <code>{u.telegram_id}</code> @{esc(u.username or '')}{mark}{pedidos}")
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
        # v1.7.0: el motivo se elige con BOTONES (sin teclear).
        uid = int(callback_data.arg)
        if await bundle.session.get(User, uid) is None:
            await call.answer("No encontrado", show_alert=True)
            return
        await call.answer()
        await safe_edit(
            call.message,
            box("⛔ Suspender cliente", [
                "Elige el motivo de la suspensión:",
                "El cliente será notificado con este motivo.",
            ]),
            suspend_reasons_keyboard(uid),
        )
        return
    if action == "suspend_go":
        uid_s, _, code = callback_data.arg.partition(".")
        target = await bundle.session.get(User, int(uid_s)) if uid_s.isdigit() else None
        if target is None or code not in SUSPEND_REASONS:
            await call.answer("No encontrado", show_alert=True)
            return
        reason = SUSPEND_REASONS[code]
        await users_service.suspend(bundle.session, target, reason, actor_id=call.from_user.id)
        await bundle.notifier.user_message(
            target.telegram_id, f"⛔ Tu cuenta fue suspendida. Motivo: {reason}"
        )
        await call.answer("Cliente suspendido")
        await _render_client_view(call, bundle, target.id)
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
            # v1.6.10 (BUG-08): los importes del proveedor por separado —
            # venta (histórico intacto), importe comercial (amountCents,
            # débito al crédito del cliente) y coste real (yourCostCents).
            # Orden remota y etapas ya completadas: recuperar desde lo
            # pendiente sin repetir compras ni abonos.
            (
                f"HProxy: importe {fmt_usd(order.provider_amount_cents)} · coste {fmt_usd(order.provider_cost_cents)}"
                if order.provider_amount_cents is not None or order.provider_cost_cents is not None
                else "HProxy: importes pendientes de aprovisionar"
            ),
            (
                f"Orden remota: <code>{esc(order.provider_order_id)}</code> ({order.provider_status or '—'})"
                if order.provider_order_id else "Orden remota: no creada (la compra puede reintentarse)"
            ),
            f"Motivo: {esc(order.review_reason or '—')}",
        ])
        rows = []
        if order.status == "review":
            rows.append([btn("🔁 Reintentar aprovisionamiento", AdminCB(section="incidents", action="retry", arg=str(oid)).pack())])
            rows.append([btn("↩️ Reembolsar", AdminCB(section="incidents", action="refund", arg=str(oid)).pack())])
        if order.status in ("awaiting_payment", "review"):
            # v1.6.7: recuperación de facturas históricas con el payment_id
            # auténtico (verificado contra la API antes de usarse).
            rows.append([btn("🧾 Adjuntar payment_id NOWPayments", AdminCB(section="incidents", action="recover_pay", arg=str(oid)).pack())])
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
        # v1.7.0 (BUG-E): la pantalla se ACTUALIZA tras la acción (antes se
        # quedaba congelada mostrando el pedido ya reprovisionado).
        await _render_incidents(call, bundle)
        return
    if action == "recover_pay":
        # v1.6.7: el admin aporta el payment_id auténtico (copiado del panel de
        # NOWPayments) de una factura histórica pendiente. Se VERIFICA contra
        # la API (GET /v1/payment/{id}, solo x-api-key) antes de adjuntarlo:
        # sin email ni contraseña del panel.
        oid = int(callback_data.arg)
        order = await bundle.session.get(Order, oid)
        if order is None:
            await call.answer("No encontrado", show_alert=True)
            return
        await state.update_data(intent=f"np_recover:{oid}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(
            call.message,
            box("🧾 Recuperar pago NOWPayments", [
                f"Pedido: <code>{esc(order.number)}</code>",
                "Envía el payment_id numérico tal como aparece en el panel",
                "de NOWPayments (Payments → detalle del pago).",
                "Se verificará contra la API antes de adjuntarlo; si no",
                "pertenece a esta factura/pedido será rechazado.",
            ]),
            _cancel_kb(),
        )
        await call.answer()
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
        await call.answer()
        await _render_ticket(call, bundle, int(callback_data.arg))
        return
    if action == "reply":
        # v1.7.0: respuestas rápidas por BOTONES (sin teclear).
        tid = int(callback_data.arg)
        ticket = await bundle.session.get(SupportTicket, tid)
        if ticket is None:
            await call.answer("No encontrado", show_alert=True)
            return
        await call.answer()
        await safe_edit(
            call.message,
            box(f"🛟 Respuesta al ticket #{ticket.id}", [
                f"Asunto: {esc(ticket.subject)}",
                "Elige una respuesta rápida; se envía al cliente al instante.",
            ]),
            ticket_replies_keyboard(tid),
        )
        return
    if action == "reply_go":
        tid_s, _, code = callback_data.arg.partition(".")
        body = TICKET_REPLIES.get(code)
        if not tid_s.isdigit() or body is None:
            await call.answer("Respuesta no válida", show_alert=True)
            return
        ticket = await support_service.reply_ticket(bundle.session, int(tid_s), body, call.from_user.id)
        if ticket:
            target = await bundle.session.get(User, ticket.user_id)
            if target:
                await bundle.notifier.user_message(
                    target.telegram_id,
                    f"🛟 Respuesta a tu ticket #{ticket.id}:\n\n{body[:1500]}",
                )
        if code == "resolved":
            # La respuesta «resolved» también cierra el ticket.
            await support_service.close_ticket(bundle.session, int(tid_s), call.from_user.id)
            await call.answer("Respuesta enviada y ticket cerrado")
            await _render_incidents(call, bundle)
        else:
            await call.answer("Respuesta enviada")
            await _render_ticket(call, bundle, int(tid_s))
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
        # v1.7.0: resolución por BOTONES (sin teclear).
        rid = int(callback_data.arg)
        report = await bundle.session.get(AbuseReport, rid)
        if report is None:
            await call.answer("No encontrado", show_alert=True)
            return
        await call.answer()
        await safe_edit(
            call.message,
            box(f"🚩 Resolver reporte #{report.id}", [
                f"Categoría: {esc(report.category)}",
                "Elige la resolución; el reporte queda cerrado con ella.",
            ]),
            abuse_resolution_keyboard(rid),
        )
        return
    if action == "resolve_go":
        rid_s, _, code = callback_data.arg.partition(".")
        body = ABUSE_RESOLUTIONS.get(code)
        if not rid_s.isdigit() or body is None:
            await call.answer("Resolución no válida", show_alert=True)
            return
        await abuse_service.resolve_report(bundle.session, int(rid_s), body, call.from_user.id)
        await call.answer("Reporte cerrado")
        await _render_incidents(call, bundle)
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
        # v1.6.7: recuperación de facturas históricas con el payment_id
        # auténtico (verificado contra la API antes de adjuntarse). Es la vía
        # oficial para pedidos pendientes creados antes de v1.6.7.
        rows.append([btn(
            f"🧾 Recuperar pago {esc(o.number)}",
            AdminCB(section="incidents", action="recover_pay", arg=str(o.id)).pack(),
        )])
    if not (reviews or tickets or reports or stale):
        lines += "\n\n✅ Todo en orden."
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    await safe_edit(call.message, lines, kb(rows))


# ---------------------------------------------------------------- sistema


@router.callback_query(AdminCB.filter(F.section == "system"))
async def system_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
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
                # v1.8.0: sin botón «Credenciales» — los bloques se muestran
                # AQUÍ y se corrigen en el .env (secrets del servidor).
                await call.answer("⛔ No se pudieron activar las ventas: mira los detalles", show_alert=True)
                await safe_edit(
                    call.message,
                    box("⛔ Ventas NO activadas", blockers)
                    + "\n\n<i>Antes de activar, corrige lo anterior en las credenciales del "
                    "servidor (.env) y vuelve a intentarlo. Son consultas de solo lectura.</i>",
                    reply_markup=kb([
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
                    "⚠️ Ventas activadas, pero: " + ", ".join(missing)
                    + ". En producción la puerta comercial bloqueará las ventas.",
                    show_alert=True,
                )
                await _render_dashboard(call, bundle)
                return
        await call.answer(f"Ventas {'activadas' if new_value else 'pausadas'}", show_alert=True)
        await _render_dashboard(call, bundle)
        return

    await state.clear()
    await _render_dashboard(call, bundle)
    await call.answer()


async def _render_dashboard(call: CallbackQuery, bundle) -> None:
    """v1.6.5: sin Mantenimiento, los controles de sistema vuelven al
    dashboard tras cada cambio (una sola pantalla que manda)."""
    from app.bot.handlers.admin import _dashboard

    text, markup = await _dashboard(bundle)
    await safe_edit(call.message, text, reply_markup=markup)
