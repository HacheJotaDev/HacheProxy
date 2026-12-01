"""Panel de administración: acceso, dashboard y sub-pantalla de precios.

Protección: filtro AdminFilter (autorización por ID de Telegram) aplicado a
mensajes Y callbacks de este router. Toda acción queda en audit_logs (el
registro se ESCRIBE siempre; el visor de auditoría salió del panel en v1.6.5).

v1.1 (auditoría):
- Las secciones de navegación limpian el estado FSM: antes, un admin a mitad
  de una entrada de valor que pulsara «Panel» dejaba el estado colgado y su
  siguiente texto se aplicaba como ajuste (BUG-108/115).
- La entrada de valores responde UN solo mensaje con teclado (antes se
  enviaban dos mensajes y siempre el mismo panel genérico) y hace rollback
  de la sesión si el valor no se pudo aplicar (BUG-115).
- El botón de recargo por producto ya funciona: la versión 1.0.2 usaba
  `state` sin declararlo en la firma → NameError (BUG-101).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from app.bot.keyboards import AdminCB, btn, kb
from app.bot.states import AdminStates
from app.bot.utils import SEP, box, esc, safe_edit
from app.db.models import Order, User
from app.logging_setup import get_logger
from app.money import fmt_usd, parse_percent, parse_usd_amount
from app.services import abuse as abuse_service
from app.services import audit, ledger
from app.services import support as support_service
from app.services import users as users_service
from app.services.settings_service import SettingsService

logger = get_logger(__name__)

from app.bot.middlewares import AdminFilter  # noqa: E402

router = Router(name="admin")
router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())


def _admin_kb(pending: int = 0, live: bool = False) -> InlineKeyboardMarkup:
    """v1.6.5: panel limpio — tres secciones (Alertas, Productos y precios,
    Clientes) y los dos controles de sistema directos en el dashboard:
    el interruptor de aprovisionamiento real y la prueba de credenciales.
    Exportar, Mantenimiento y Auditoría desaparecieron del panel (el
    diagnóstico de monedas vive en scripts/costs_report.py --coins)."""
    alerts = f"🚨 Alertas · {pending}" if pending else "🚨 Alertas"
    return kb([
        [btn(alerts, AdminCB(section="incidents").pack()),
         btn("🛒 Productos y precios", AdminCB(section="catalog").pack())],
        [btn("👥 Clientes", AdminCB(section="clients").pack())],
        [btn("🔁 Aprovisionamiento: " + ("ON → OFF" if live else "OFF → ON"),
             AdminCB(section="system", action="toggle_live").pack()),
         btn("🔐 Credenciales", AdminCB(section="system", action="test_auth").pack())],
        [btn("« Volver al menú del cliente", AdminCB(section="exit").pack())],
    ])


def _panel_kb() -> InlineKeyboardMarkup:
    """Retorno al panel (dashboard) desde los flujos de entrada de datos."""
    return kb([[btn("🛠 Volver al panel", AdminCB(section="dash").pack())]])


async def _dashboard(bundle) -> tuple[str, InlineKeyboardMarkup]:
    """v1.6.5: dashboard-tarjeta — resumen del negocio, estado y pendiente,
    con todas las secciones a un clic. Con Mantenimiento fuera, lo que
    cambia decisiones (modo simulado/comercial del proveedor) vuelve aquí;
    el detalle de la pasarela vive en «Credenciales»."""
    session = bundle.session
    now = datetime.now(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    sums_today = await ledger.sums_by_type(session, today)
    sums_week = await ledger.sums_by_type(session, today - timedelta(days=7))
    sums_month = await ledger.sums_by_type(session, today - timedelta(days=30))

    def _periodo(label: str, sums) -> str:
        revenue = sums["revenue"]["credit"] - sums["revenue"]["debit"]
        return (
            f"{label}: Ingresos {fmt_usd(revenue)} · "
            f"Bruto {fmt_usd(ledger.gross_profit_cents(sums))} · "
            f"Neto {fmt_usd(ledger.net_profit_cents(sums))}"
        )

    res = await session.execute(select(Order.status, func.count(Order.id)).group_by(Order.status))
    status_counts = {status: int(cnt) for status, cnt in res.all()}

    balance = await bundle.settings_svc.get_provider_balance_cents()
    threshold = await bundle.settings_svc.get_provider_min_balance_cents()
    live = await bundle.settings_svc.get_live_orders_enabled()
    counts = await bundle.catalog.counts()

    reviews = await bundle.orders.by_status("review", limit=5)
    stale = await bundle.orders.stale_awaiting_payment(older_than_hours=2, limit=10)
    open_tickets = await support_service.open_tickets(session, limit=5)
    open_abuse = await abuse_service.open_reports(session, limit=5)
    pending = len(reviews) + len(stale) + len(open_tickets) + len(open_abuse)

    orders_line = " · ".join(f"{k}: {v}" for k, v in status_counts.items() if v) or "sin pedidos todavía"
    resumen = box("📊 Dashboard", [
        _periodo("Hoy", sums_today),
        _periodo("7 días", sums_week),
        _periodo("30 días", sums_month),
    ])
    mock_provider = bundle.settings.hproxy_api_mode == "mock"
    estado = box("🚦 Estado", [
        f"Aprovisionamiento real: {'✅ ON' if live else '⛔ OFF'}",
        f"Modo proveedor: {'SIMULADO (catálogo DEMO)' if mock_provider else 'live (comercial)'}",
        f"Saldo proveedor: {fmt_usd(balance) if balance is not None else '—'} (umbral {fmt_usd(threshold)})",
        f"Catálogo: {counts['available']} disponibles · {counts['enabled']} a la venta",
        f"Pedidos: {orders_line}",
    ])
    pendiente = box("📌 Pendiente", [
        f"Pedidos en revisión: {len(reviews)}",
        f"Tickets abiertos: {len(open_tickets)}",
        f"Reportes de abuso: {len(open_abuse)}",
        f"Pagos antiguos sin confirmar: {len(stale)}",
    ])
    text = f"{resumen}\n\n{SEP}\n\n{estado}\n\n{SEP}\n\n{pendiente}"
    return text, _admin_kb(pending, live)


@router.message(Command("admin"))
async def admin_cmd(message: Message, bundle, user, state: FSMContext):
    """v1.6.3: /admin abre directamente el dashboard — la pantalla-título
    anterior solo repetía los nombres de los botones que están debajo."""
    await state.clear()
    text, markup = await _dashboard(bundle)
    await message.answer(text, reply_markup=markup)


@router.callback_query(AdminCB.filter(F.section == "exit"))
async def admin_exit(call: CallbackQuery, bundle, user, state: FSMContext):
    from app.bot.keyboards import main_menu

    await state.clear()
    # Misma pantalla de menú que «Menú principal» del cliente: una sola
    # representación del menú en todo el bot (v1.6.2: con contacto directo).
    username = (bundle.settings.support_username or "").strip().lstrip("@")
    await safe_edit(
        call.message, "Menú principal",
        main_menu(user.role == "admin", support_username=username),
    )
    await call.answer()


# ---------------------------------------------------------------- dashboard


@router.callback_query(AdminCB.filter(F.section == "dash"))
async def admin_dashboard(call: CallbackQuery, bundle, state: FSMContext):
    await state.clear()
    text, markup = await _dashboard(bundle)
    await safe_edit(call.message, text, reply_markup=markup)
    await call.answer()


# ---------------------------------------------------------------- precios


@router.callback_query(AdminCB.filter(F.section == "pricing"))
async def pricing_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    if action == "toggle_fees":
        current = await bundle.settings_svc.get_include_fees()
        await bundle.settings_svc.set("include_fees_in_price", not current, updated_by=call.from_user.id)
        await audit.log(bundle.session, "setting.include_fees", actor_type="admin",
                        actor_id=call.from_user.id, entity_type="setting", data={"value": not current})
        await call.answer("Actualizado")
        await _render_pricing(call, bundle)
        return
    if action == "set":
        key = callback_data.arg
        prompts = {
            "global_markup": "Envía el recargo global en % (ej. 100):",
            "fee_percent": "Envía la comisión estimada en % (ej. 0.5):",
            "min_profit": "Envía el beneficio mínimo en USD (ej. 0.50):",
            "price_floor": "Envía el suelo de precio en USD (ej. 1.00):",
        }
        await state.update_data(intent=f"setting:{key}")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(call.message, prompts.get(key, "Envía el valor:"), reply_markup=_cancel_kb())
        await call.answer()
        return
    # Vista principal de la sección (navegación: limpia flujos previos)
    await state.clear()
    await _render_pricing(call, bundle)
    await call.answer()


async def _render_pricing(call: CallbackQuery, bundle) -> None:
    """Pinta la sub-pantalla de precio automático (v1.6.5: ya no es una
    sección propia del panel — se abre desde «Productos y precios»).

    El control es simple: UN recargo global para los productos sin precio
    directo y precio directo por producto en la lista de arriba."""
    global_markup = await bundle.settings_svc.get_markup_percent()
    fee = await bundle.settings_svc.get_fee_percent()
    include_fees = await bundle.settings_svc.get_include_fees()
    min_profit = await bundle.settings_svc.get_min_profit_cents()
    floor = await bundle.settings_svc.get_price_floor_cents()

    text = (
        box("🧮 Precio automático", [
            f"Recargo global: {global_markup}%",
            f"Comisión estimada: {fee}%",
            f"Comisiones incluidas en el precio: {'sí' if include_fees else 'no'}",
            f"Beneficio mínimo aceptable: {fmt_usd(min_profit)}",
            f"Suelo de precio: {fmt_usd(floor)}",
        ])
        + "\n\n<i>Sin precio directo, cada producto se vende a costo + recargo "
        "global. El precio directo se fija por producto, arriba en "
        "«Productos y precios».</i>"
    )
    rows = [
        [btn("✏️ Recargo global", AdminCB(section="pricing", action="set", arg="global_markup").pack()),
         btn("✏️ Comisión %", AdminCB(section="pricing", action="set", arg="fee_percent").pack())],
        [btn("✏️ Beneficio mínimo", AdminCB(section="pricing", action="set", arg="min_profit").pack()),
         btn("✏️ Suelo de precio", AdminCB(section="pricing", action="set", arg="price_floor").pack())],
        [btn("🔁 Incluir comisiones: " + ("sí → no" if include_fees else "no → sí"),
             AdminCB(section="pricing", action="toggle_fees").pack())],
        [btn("‹ Productos", AdminCB(section="catalog").pack())],
    ]
    await safe_edit(call.message, text, kb(rows))


def _cancel_kb() -> InlineKeyboardMarkup:
    """Cancelación para los flujos de entrada de datos del panel."""
    return kb([[btn("✕ Cancelar", AdminCB(section="dash").pack())]])


# ---------------------------------------------------------------- FSM de valores (compartido con admin_ops)


@router.message(AdminStates.waiting_value, F.text)
async def admin_value_input(message: Message, state: FSMContext, bundle, user):
    data = await state.get_data()
    intent = data.get("intent") or ""
    text = (message.text or "").strip()
    admin_id = user.telegram_id
    await state.clear()

    try:
        if intent.startswith("setting:"):
            await _apply_setting(bundle, intent.split(":", 1)[1], text, admin_id)
            await message.answer(f"✅ Valor actualizado: <b>{esc(text)}</b>", reply_markup=_panel_kb())
        elif intent.startswith("product_price:"):
            # v1.6.4: precio de venta DIRECTO por producto — exacto.
            pid = int(intent.split(":", 1)[1])
            if text.lower() in {"none", "quitar", "-"}:
                cents = None
            else:
                cents = parse_usd_amount(text)
                if cents is None or cents <= 0:
                    raise ValueError("Importe no válido (envía un precio mayor que 0)")
            await bundle.catalog.set_price_override(pid, cents, actor_id=admin_id)
            await message.answer(
                "✅ Precio de venta del producto #{pid} = "
                + (f"{fmt_usd(cents)}/unidad (tu precio)" if cents is not None
                   else "automático (costo + recargo global)"),
                reply_markup=_panel_kb(),
            )
        elif intent.startswith("suspend:"):
            uid = int(intent.split(":", 1)[1])
            target = await bundle.session.get(User, uid)
            if target is None:
                raise ValueError("Usuario no encontrado")
            await users_service.suspend(bundle.session, target, text, actor_id=admin_id)
            await bundle.notifier.user_message(
                target.telegram_id, f"⛔ Tu cuenta fue suspendida. Motivo: {esc(text)}"
            )
            await message.answer(
                f"✅ Usuario <code>{target.telegram_id}</code> suspendido.", reply_markup=_panel_kb()
            )
        elif intent.startswith("ticket_reply:"):
            tid = int(intent.split(":", 1)[1])
            ticket = await support_service.reply_ticket(bundle.session, tid, text, admin_id)
            if ticket:
                target = await bundle.session.get(User, ticket.user_id)
                if target:
                    await bundle.notifier.user_message(
                        target.telegram_id,
                        f"🛟 Respuesta a tu ticket #{ticket.id}:\n\n{esc(text[:1500])}",
                    )
            await message.answer(f"✅ Respuesta enviada al ticket #{tid}.", reply_markup=_panel_kb())
        elif intent.startswith("abuse_resolve:"):
            rid = int(intent.split(":", 1)[1])
            await abuse_service.resolve_report(bundle.session, rid, text, admin_id)
            await message.answer(f"✅ Reporte #{rid} cerrado.", reply_markup=_panel_kb())
        elif intent.startswith("np_recover:"):
            # v1.6.7: recuperación de facturas históricas con el payment_id
            # auténtico. Se verifica contra la API de NOWPayments (solo API
            # key) y se exige asociación con la factura/pedido local antes de
            # aplicarse: nunca se cuenta un pago ajeno ni se fuerza la base.
            oid = int(intent.split(":", 1)[1])
            order = await bundle.session.get(Order, oid)
            if order is None:
                raise ValueError("Pedido no encontrado")
            result = await bundle.payments.recover_order_payment(order, text, actor_id=admin_id)
            if result.get("ok"):
                outcome = result.get("outcome")
                if outcome == "paid":
                    await message.answer(
                        f"✅ Pago verificado contra NOWPayments ({esc(result.get('status') or 'finished')}). "
                        f"El pedido {esc(order.number)} continúa su proceso.",
                        reply_markup=_panel_kb(),
                    )
                elif outcome == "partial":
                    await message.answer(
                        f"⚠️ Pago parcial verificado en el pedido {esc(order.number)}: en revisión.",
                        reply_markup=_panel_kb(),
                    )
                else:
                    await message.answer(
                        f"ℹ️ Payment_id adjuntado y verificado (estado: "
                        f"{esc(result.get('status') or outcome or '—')}).",
                        reply_markup=_panel_kb(),
                    )
            else:
                reason = result.get("reason")
                detail = {
                    "verificacion_fallida": "la API de NOWPayments no devolvió ese pago",
                    "no_asociado": "el pago existe pero NO pertenece a esta factura/pedido",
                    "payment_id_de_otro_registro": "ese payment_id ya está asociado a otro pago local",
                    "sin_factura": "el pedido no tiene factura local",
                }.get(reason, "no se pudo recuperar")
                await message.answer(
                    f"⛔ Recuperación rechazada ({detail}). Nada fue modificado.",
                    reply_markup=_panel_kb(),
                )
        else:
            await message.answer("Entrada no reconocida. Vuelve a abrir el panel.", reply_markup=_panel_kb())
        await bundle.session.commit()
    except ValueError as exc:
        await bundle.session.rollback()  # v1.1: no dejar cambios a medias en sesión
        await message.answer(f"⛔ Valor no válido: {esc(str(exc))}", reply_markup=_panel_kb())
    except Exception:
        await bundle.session.rollback()
        logger.exception("Fallo aplicando valor de admin")
        await message.answer("⚠️ Error aplicando el valor. Revisa el log.", reply_markup=_panel_kb())


async def _apply_setting(bundle, key: str, text: str, admin_id: int) -> None:
    svc: SettingsService = bundle.settings_svc
    if key == "global_markup":
        val = parse_percent(text)
        if val is None:
            raise ValueError("Porcentaje no válido")
        await svc.set("global_markup_percent", str(val), updated_by=admin_id)
    elif key == "fee_percent":
        val = parse_percent(text)
        if val is None or val >= 100:
            raise ValueError("La comisión debe ser un % entre 0 y 100")
        await svc.set("estimated_fee_percent", str(val), updated_by=admin_id)
    elif key == "min_profit":
        cents = parse_usd_amount(text)
        if cents is None:
            raise ValueError("Importe no válido")
        await svc.set("min_profit_cents", cents, updated_by=admin_id)
    elif key == "price_floor":
        cents = parse_usd_amount(text)
        if cents is None:
            raise ValueError("Importe no válido")
        await svc.set("price_floor_cents", cents, updated_by=admin_id)
    else:
        raise ValueError("Ajuste desconocido")
    await audit.log(bundle.session, f"setting.{key}", actor_type="admin", actor_id=admin_id,
                    entity_type="setting", data={"value": text})
