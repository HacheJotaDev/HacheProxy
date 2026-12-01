"""Panel de administración: acceso, dashboard, configuración de precios y FSM.

Protección: filtro AdminFilter (autorización por ID de Telegram) aplicado a
mensajes Y callbacks de este router. Toda acción queda en audit_logs.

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
from app.bot.utils import esc, safe_edit
from app.db.models import Order, PricingRule, User
from app.logging_setup import get_logger
from app.money import fmt_usd, parse_percent, parse_usd_amount
from app.services import abuse as abuse_service
from app.services import audit, ledger
from app.services import support as support_service
from app.services import users as users_service
from app.services.catalog import CATEGORY_LABELS
from app.services.settings_service import SettingsService

logger = get_logger(__name__)

from app.bot.middlewares import AdminFilter  # noqa: E402

router = Router(name="admin")
router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())


def _admin_kb() -> InlineKeyboardMarkup:
    """Panel principal: agrupado por categorías de operación."""
    return kb([
        [btn("📊 Dashboard", AdminCB(section="dash").pack()),
         btn("🚨 Alertas", AdminCB(section="incidents").pack())],
        [btn("🧮 Precios", AdminCB(section="pricing").pack()),
         btn("🗂 Catálogo", AdminCB(section="catalog").pack())],
        [btn("👥 Clientes", AdminCB(section="clients").pack())],
        [btn("🔧 Mantenimiento", AdminCB(section="maintenance").pack()),
         btn("📤 Exportar", AdminCB(section="export").pack())],
        [btn("📝 Auditoría", AdminCB(section="audit").pack())],
        [btn("« Volver al menú del cliente", AdminCB(section="exit").pack())],
    ])


def _panel_kb() -> InlineKeyboardMarkup:
    """Retorno al panel desde los flujos de entrada de datos."""
    return kb([[btn("🛠 Volver al panel", AdminCB(section="dash").pack())]])


PANEL_TITLE = (
    "<b>🛠 Panel de administración</b>\n\n"
    "Operación: <b>Dashboard</b> · <b>Alertas</b>\n"
    "Comercio: <b>Precios</b> · <b>Catálogo</b>\n"
    "Clientes y sistema: <b>Clientes</b> · <b>Mantenimiento</b> · <b>Exportar</b> · <b>Auditoría</b>"
)


@router.message(Command("admin"))
async def admin_cmd(message: Message, user, state: FSMContext):
    await state.clear()
    await message.answer(PANEL_TITLE, reply_markup=_admin_kb())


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
    session = bundle.session
    now = datetime.now(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=7)
    month = today - timedelta(days=30)

    sums_today = await ledger.sums_by_type(session, today)
    sums_week = await ledger.sums_by_type(session, week)
    sums_month = await ledger.sums_by_type(session, month)

    res = await session.execute(select(Order.status, func.count(Order.id)).group_by(Order.status))
    status_counts = {status: int(cnt) for status, cnt in res.all()}

    balance = await bundle.settings_svc.get_provider_balance_cents()
    threshold = await bundle.settings_svc.get_provider_min_balance_cents()
    live = await bundle.settings_svc.get_live_orders_enabled()

    open_tickets = len(await support_service.open_tickets(session))
    open_abuse = len(await abuse_service.open_reports(session))

    def _money(label: str, sums) -> str:
        revenue = sums["revenue"]["credit"] - sums["revenue"]["debit"]
        gross = ledger.gross_profit_cents(sums)
        net = ledger.net_profit_cents(sums)
        return (
            f"<b>{label}</b>\n"
            f"· Ingresos {fmt_usd(revenue)} · Bruto {fmt_usd(gross)} · Neto {fmt_usd(net)}"
        )

    counts = await bundle.catalog.counts()
    review_orders = status_counts.get("review", 0)
    store_coins = await bundle.settings_svc.get_enabled_currencies()
    text = (
        "<b>📊 Dashboard</b>\n\n"
        + "\n".join([_money("Hoy", sums_today), "", _money("Últimos 7 días", sums_week), "",
                     _money("Últimos 30 días", sums_month)])
        + "\n\n<b>Pedidos por estado</b>\n"
        + " · ".join(f"{k}: {v}" for k, v in status_counts.items() if v)
        + "\n\n<b>Proveedor</b>\n"
        f"· Saldo: {fmt_usd(balance) if balance is not None else '—'} (umbral {fmt_usd(threshold)})\n"
        f"· Aprovisionamiento real: <b>{'✅ habilitado' if live else '⛔ deshabilitado'}</b>\n"
        "\n<b>Catálogo</b>\n"
        f"· Disponibles: {counts['available']} · A la venta: {counts['enabled']}\n"
        f"· Precio pendiente de verificar: {counts['pending_cost']} · Retirados: {counts['retired']}\n"
        f"· Monedas de pago habilitadas en la tienda: {len(store_coins)}"
        + (f" ({esc(', '.join(store_coins))})" if store_coins else " (las del comercio NOWPayments)")
        + "\n\n<b>Pendiente de gestión</b>\n"
        f"· Pedidos en revisión: {review_orders}\n"
        f"· Tickets abiertos: {open_tickets}\n"
        f"· Reportes de abuso: {open_abuse}\n"
        "\n<b>Sistema</b>\n"
        f"· Modo proveedor: {esc(bundle.settings.hproxy_api_mode)} · "
        f"NOWPayments sandbox: {'sí' if bundle.settings.nowpayments_sandbox else 'no'}"
    )
    await safe_edit(call.message, text, reply_markup=_admin_kb())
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
    if action == "catrule":
        await state.update_data(intent="catrule")
        await state.set_state(AdminStates.waiting_value)
        await safe_edit(
            call.message,
            "Envía la regla como <code>categoria:porcentaje</code> (ej. <code>residential:120</code>) "
            "o <code>categoria:quitar</code> para desactivarla.\nCategorías: "
            + ", ".join(CATEGORY_LABELS.keys()),
            reply_markup=_cancel_kb(),
        )
        await call.answer()
        return

    # Vista principal de la sección (navegación: limpia flujos previos)
    await state.clear()
    await _render_pricing(call, bundle)
    await call.answer()


async def _render_pricing(call: CallbackQuery, bundle) -> None:
    """Pinta la vista principal de precios (sin responder el callback)."""
    global_markup = await bundle.settings_svc.get_markup_percent()
    fee = await bundle.settings_svc.get_fee_percent()
    include_fees = await bundle.settings_svc.get_include_fees()
    min_profit = await bundle.settings_svc.get_min_profit_cents()
    floor = await bundle.settings_svc.get_price_floor_cents()

    rules = (await bundle.session.execute(select(PricingRule))).scalars()
    rule_lines = []
    for r in rules:
        if not r.enabled:
            continue
        scope = "global" if r.scope == "global" else f"{r.scope}:{esc(r.category or r.product_id)}"
        detail = f"recargo {r.markup_percent}%" if r.markup_percent is not None else f"suelo {r.min_price_cents}c"
        rule_lines.append(f"· {scope}: {detail}")

    text = (
        "<b>🧮 Precios y recargos</b>\n\n"
        f"· Recargo global: <b>{global_markup}%</b>\n"
        f"· Comisión estimada: <b>{fee}%</b>\n"
        f"· Comisiones incluidas en el precio: <b>{'sí' if include_fees else 'no'}</b>\n"
        f"· Beneficio mínimo aceptable: <b>{fmt_usd(min_profit)}</b>\n"
        f"· Suelo de precio: <b>{fmt_usd(floor)}</b>\n\n"
        "<b>Reglas adicionales</b>\n"
        + ("\n".join(rule_lines) if rule_lines else "· Sin reglas adicionales.")
    )
    rows = [
        [btn("✏️ Recargo global", AdminCB(section="pricing", action="set", arg="global_markup").pack()),
         btn("✏️ Comisión %", AdminCB(section="pricing", action="set", arg="fee_percent").pack())],
        [btn("✏️ Beneficio mínimo", AdminCB(section="pricing", action="set", arg="min_profit").pack()),
         btn("✏️ Suelo de precio", AdminCB(section="pricing", action="set", arg="price_floor").pack())],
        [btn("🔁 Incluir comisiones: " + ("sí → no" if include_fees else "no → sí"),
             AdminCB(section="pricing", action="toggle_fees").pack())],
        [btn("📂 Regla por categoría", AdminCB(section="pricing", action="catrule").pack())],
        [btn("‹ Panel", AdminCB(section="dash").pack())],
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
        elif intent.startswith("product_markup:"):
            pid = int(intent.split(":", 1)[1])
            if text.lower() in {"none", "quitar", "-"}:
                percent = None
            else:
                percent = parse_percent(text)
                if percent is None:
                    raise ValueError("Porcentaje no válido")
            await bundle.catalog.set_markup_override(pid, percent, actor_id=admin_id)
            await message.answer(
                f"✅ Recargo del producto #{pid} = {percent if percent is not None else 'heredado'}",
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
        elif intent == "catrule":
            await _apply_catrule(bundle, text, admin_id)
            await message.answer("✅ Regla de categoría aplicada.", reply_markup=_panel_kb())
        elif intent == "provider_balance":
            cents = parse_usd_amount(text)
            if cents is None:
                raise ValueError("Importe no válido")
            await bundle.settings_svc.set("provider_balance_cents", cents, updated_by=admin_id)
            await message.answer(f"✅ Balance manual del proveedor = {fmt_usd(cents)}", reply_markup=_panel_kb())
        elif intent == "min_balance":
            cents = parse_usd_amount(text)
            if cents is None:
                raise ValueError("Importe no válido")
            await bundle.settings_svc.set("provider_min_balance_alert_cents", cents, updated_by=admin_id)
            await message.answer(f"✅ Umbral de alerta = {fmt_usd(cents)}", reply_markup=_panel_kb())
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


async def _apply_catrule(bundle, text: str, admin_id: int) -> None:
    category, _, value = text.partition(":")
    category = category.strip().lower()
    value = value.strip().lower()
    row = (
        await bundle.session.execute(
            select(PricingRule).where(PricingRule.scope == "category", PricingRule.category == category)
        )
    ).scalar_one_or_none()
    if value == "quitar":
        if row is None:
            raise ValueError("No existe esa regla")
        row.enabled = False
        await audit.log(bundle.session, "pricing.category_rule_disabled", actor_type="admin",
                        actor_id=admin_id, entity_type="pricing_rule", entity_id=row.id)
        return
    percent = parse_percent(value)
    if percent is None:
        raise ValueError("Porcentaje no válido (o usa 'quitar')")
    if row is None:
        row = PricingRule(scope="category", category=category, markup_percent=percent,
                         enabled=True, updated_by=admin_id)
        bundle.session.add(row)
    else:
        row.markup_percent = percent
        row.enabled = True
        row.updated_by = admin_id
    await bundle.session.flush()
    await audit.log(bundle.session, "pricing.category_rule_set", actor_type="admin", actor_id=admin_id,
                    entity_type="pricing_rule", entity_id=row.id, data={"percent": str(percent)})
