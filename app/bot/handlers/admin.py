"""Panel de administración: acceso, dashboard, precios por botones y
actualización del bot (/updateBot).

Protección: filtro AdminFilter (autorización por ID de Telegram) aplicado a
mensajes Y callbacks de este router. Toda acción queda en audit_logs.

v1.7.0 — TODO POR BOTONES:
- Los cuatro ajustes del precio automático (recargo global, comisión,
  beneficio mínimo, suelo de precio) se cambian con steppers y presets:
  cada toque se guarda al instante y re-renderiza el editor. Se elimina el
  flujo FSM «Envía el recargo global en %»: el panel ya no pide teclear
  NADA (BUG-F).
- /updateBot: buscar/instalar/reiniciar el bot desde GitHub, por botones y
  con confirmación (secciones «update»: check/install/go/restart/restart_go).
- El dashboard muestra la versión instalada y lleva el botón «♻️ Actualizar».
- La entrada FSM queda reducida a la recuperación de payment_id de
  NOWPayments (única pieza que REQUIERE un dato que solo existe en el panel
  externo de la pasarela; ver admin_ops.py).

v1.1 (auditoría) — conserva:
- Navegación limpia el estado FSM; rollback si una entrada no se aplicó.
- El handler FSM declara `state: FSMContext` (BUG-101/102, BUG-108/115).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from app.bot import texts
from app.bot.keyboards import (
    PRICING_EDITORS,
    AdminCB,
    _fmt_pricing_value,
    btn,
    kb,
    pricing_editor_keyboard,
    update_confirm_keyboard,
    update_keyboard,
)
from app.bot.middlewares import AdminFilter  # noqa: E402
from app.bot.states import AdminStates
from app.bot.utils import SEP, box, esc, pe, safe_edit
from app.db.models import Order
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services import abuse as abuse_service
from app.services import audit, ledger
from app.services import support as support_service
from app.services import updater

logger = get_logger(__name__)

router = Router(name="admin")
router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())


def _admin_kb(pending: int = 0, live: bool = False) -> InlineKeyboardMarkup:
    """v1.7.0: panel limpio con actualización integrada — tres secciones
    (Alertas, Productos y precios, Clientes), controles de sistema en el
    dashboard, «♻️ Actualizar bot» y salida al menú del cliente."""
    alerts = f"🚨 Alertas · {pending}" if pending else "🚨 Alertas"
    return kb([
        [btn(alerts, AdminCB(section="incidents").pack()),
         btn("🛒 Productos y precios", AdminCB(section="catalog").pack())],
        [btn("👥 Clientes", AdminCB(section="clients").pack())],
        [btn("🔁 Aprovisionamiento: " + ("ON → OFF" if live else "OFF → ON"),
             AdminCB(section="system", action="toggle_live").pack()),
         btn("🔐 Credenciales", AdminCB(section="system", action="test_auth").pack())],
        [btn("♻️ Actualizar bot", AdminCB(section="update", action="check").pack())],
        [btn("« Volver al menú del cliente", AdminCB(section="exit").pack())],
    ])


def _panel_kb() -> InlineKeyboardMarkup:
    """Retorno al panel (dashboard) desde los flujos de datos."""
    return kb([[btn("🛠 Volver al panel", AdminCB(section="dash").pack())]])


async def _dashboard(bundle) -> tuple[str, InlineKeyboardMarkup]:
    """v1.7.0: dashboard-tarjeta con la versión instalada visible."""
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
        f"Versión instalada: v{updater.local_version()}",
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
    """/admin abre directamente el dashboard."""
    await state.clear()
    text, markup = await _dashboard(bundle)
    await message.answer(text, reply_markup=markup)


@router.callback_query(AdminCB.filter(F.section == "exit"))
async def admin_exit(call: CallbackQuery, bundle, user, state: FSMContext):
    from app.bot.keyboards import main_menu

    await state.clear()
    username = (bundle.settings.support_username or "").strip().lstrip("@")
    await safe_edit(
        call.message, texts.MENU_TITLE,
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


# ---------------------------------------------------------------- precios (por botones)


@router.callback_query(AdminCB.filter(F.section == "pricing"))
async def pricing_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    """Ajustes del precio automático SIN teclear (v1.7.0).

    - action "edit" (arg=key)  → abre el editor del ajuste.
    - action "adj" (arg=key.token) → aplica el paso/preset y guarda al
      instante; re-renderiza el mismo editor.
    - action "toggle_fees"     → interruptor de comisiones incluidas.
    """
    action = callback_data.action or ""
    arg = callback_data.arg or ""
    if action == "toggle_fees":
        current = await bundle.settings_svc.get_include_fees()
        await bundle.settings_svc.set("include_fees_in_price", not current, updated_by=call.from_user.id)
        await audit.log(bundle.session, "setting.include_fees", actor_type="admin",
                        actor_id=call.from_user.id, entity_type="setting", data={"value": not current})
        await call.answer("Actualizado")
        await _render_pricing(call, bundle)
        return
    if action == "edit":
        key = arg
        if key not in PRICING_EDITORS:
            await call.answer("Ajuste desconocido", show_alert=True)
            return
        await call.answer()
        await _render_pricing_editor(call, bundle, key)
        return
    if action == "adj":
        key, sep, token = arg.partition(".")
        if not sep or key not in PRICING_EDITORS or not token:
            await call.answer("Ajuste no válido", show_alert=True)
            return
        new_value, clamped = await _apply_pricing_token(
            bundle, key, token, call.from_user.id,
        )
        if new_value is None:
            await call.answer("Valor fuera de rango", show_alert=True)
            return
        await call.answer(
            ("Límite alcanzado: " if clamped else "Guardado: ")
            + _fmt_pricing_value(key, new_value),
        )
        await _render_pricing_editor(call, bundle, key)
        return
    # Vista principal de la sección (navegación: limpia flujos previos)
    await state.clear()
    await _render_pricing(call, bundle)
    await call.answer()


async def _pricing_value(bundle, key: str):
    cfg = PRICING_EDITORS[key]
    if key == "global_markup":
        return await bundle.settings_svc.get_markup_percent()
    if key == "fee_percent":
        return await bundle.settings_svc.get_fee_percent()
    if key == "min_profit":
        return await bundle.settings_svc.get_min_profit_cents()
    if key == "price_floor":
        return await bundle.settings_svc.get_price_floor_cents()
    raise ValueError(f"Editor desconocido: {cfg['title']}")


async def _render_pricing(call: CallbackQuery, bundle) -> None:
    """Vista del precio automático: UN recargo global para los productos sin
    precio directo y precio directo por producto en la lista de arriba.
    v1.7.0: los ✏️ abren editores por botones (steppers + presets)."""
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
        "«Productos y precios». Todo se ajusta con botones: nada de teclear.</i>"
    )
    rows = [
        [btn("✏️ Recargo global", AdminCB(section="pricing", action="edit", arg="global_markup").pack()),
         btn("✏️ Comisión %", AdminCB(section="pricing", action="edit", arg="fee_percent").pack())],
        [btn("✏️ Beneficio mínimo", AdminCB(section="pricing", action="edit", arg="min_profit").pack()),
         btn("✏️ Suelo de precio", AdminCB(section="pricing", action="edit", arg="price_floor").pack())],
        [btn("🔁 Incluir comisiones: " + ("sí → no" if include_fees else "no → sí"),
             AdminCB(section="pricing", action="toggle_fees").pack())],
        [btn("‹ Productos", AdminCB(section="catalog").pack())],
    ]
    await safe_edit(call.message, text, kb(rows))


async def _render_pricing_editor(call: CallbackQuery, bundle, key: str) -> None:
    """Editor de un ajuste: valor actual + hint + steppers/presets."""
    cfg = PRICING_EDITORS[key]
    current = await _pricing_value(bundle, key)
    text = (
        box(cfg["title"], [
            f"Valor actual: {_fmt_pricing_value(key, current)}",
            f"Rango permitido: {_fmt_pricing_value(key, cfg['min'])} – "
            f"{_fmt_pricing_value(key, cfg['max'])}",
            f"Para qué sirve: {cfg['hint']}",
        ])
        + "\n\n<i>Cada toque en los botones se guarda al instante.</i>"
    )
    await safe_edit(call.message, text, pricing_editor_keyboard(key, current))


async def _apply_pricing_token(bundle, key: str, token: str, admin_id: int):
    """Aplica un paso ("p10"/"m25") o preset ("v75"/"v150") y guarda.

    Devuelve (nuevo_valor, clamped) o (None, False) si el token es inválido.
    """
    cfg = PRICING_EDITORS[key]
    current = await _pricing_value(bundle, key)
    current_dec = Decimal(str(current))
    lo, hi = Decimal(str(cfg["min"])), Decimal(str(cfg["max"]))
    clamped = False
    try:
        if token.startswith("v") and len(token) > 1:
            new = Decimal(token[1:])
        elif token[0:1] in {"p", "m"} and len(token) > 1:
            delta = Decimal(token[1:])
            new = current_dec + delta if token[0] == "p" else current_dec - delta
        else:
            return None, False
    except Exception:  # noqa: BLE001 — token fabricado o corrupto: nada se guarda
        return None, False
    if new < lo:
        new, clamped = lo, True
    elif new > hi:
        new, clamped = hi, True
    if cfg["is_cents"]:
        new_val = int(new.to_integral_value())
        await bundle.settings_svc.set(cfg["setting"], new_val, updated_by=admin_id)
    else:
        new_val = new.normalize()
        # format(…, "f") evita la notación científica (1.1E+2) al guardar:
        # el ajuste debe leerse igual en el panel y en el motor de precios.
        await bundle.settings_svc.set(cfg["setting"], format(new_val, "f"), updated_by=admin_id)
    await audit.log(bundle.session, f"setting.{key}", actor_type="admin", actor_id=admin_id,
                    entity_type="setting", data={"value": str(new_val)})
    await bundle.session.commit()
    return new_val, clamped


# ---------------------------------------------------------------- FSM de valores (solo np_recover)


@router.message(AdminStates.waiting_value, F.text)
async def admin_value_input(message: Message, state: FSMContext, bundle, user):
    """v1.7.0: el panel ya no pide teclear valores. La ÚNICA entrada FSM que
    queda es la recuperación de payment_id de NOWPayments (el dato solo
    existe en el panel externo de la pasarela: no hay botón posible)."""
    data = await state.get_data()
    intent = data.get("intent") or ""
    text = (message.text or "").strip()
    admin_id = user.telegram_id
    await state.clear()

    if not intent.startswith("np_recover:"):
        await message.answer(
            "⌨️ El panel funciona solo con botones: abre la sección que "
            "necesites y ajusta todo desde ahí.",
            reply_markup=_panel_kb(),
        )
        return

    try:
        oid = int(intent.split(":", 1)[1])
        order = await bundle.session.get(Order, oid)
        if order is None:
            raise ValueError("Pedido no encontrado")
        # v1.6.7: recuperación de facturas históricas con el payment_id
        # auténtico. Se verifica contra la API de NOWPayments (solo API
        # key) y se exige asociación con la factura/pedido local antes de
        # aplicarse: nunca se cuenta un pago ajeno ni se fuerza la base.
        result = await bundle.payments.recover_order_payment(order, text, actor_id=admin_id)
        if result.get("ok"):
            outcome = result.get("outcome")
            if outcome == "paid":
                await message.answer(
                    pe("✅ Pago verificado contra NOWPayments ")
                    + f"({esc(result.get('status') or 'finished')}). "
                    f"El pedido {esc(order.number)} continúa su proceso.",
                    reply_markup=_panel_kb(),
                )
            elif outcome == "partial":
                await message.answer(
                    pe("⚠️ Pago parcial verificado en el pedido ")
                    + f"{esc(order.number)}: en revisión.",
                    reply_markup=_panel_kb(),
                )
            else:
                await message.answer(
                    pe("ℹ️ Payment_id adjuntado y verificado (estado: ")
                    + f"{esc(result.get('status') or outcome or '—')}).",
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
                pe("⛔ Recuperación rechazada ") + f"({detail}). Nada fue modificado.",
                reply_markup=_panel_kb(),
            )
        await bundle.session.commit()
    except ValueError as exc:
        await bundle.session.rollback()
        await message.answer(pe(f"⛔ {esc(str(exc))}"), reply_markup=_panel_kb())
    except Exception:
        await bundle.session.rollback()
        logger.exception("Fallo aplicando valor de admin")
        await message.answer(pe("⚠️ Error aplicando el valor. Revisa el log."), reply_markup=_panel_kb())


# ---------------------------------------------------------------- actualización del bot


def _update_text(remote: updater.RemoteState) -> str:
    """Pantalla de /updateBot: versión local, remota y estado."""
    local = updater.local_version()
    lines = ["🤖 <b>Actualizar bot</b>", ""]
    lines.append(f"Versión instalada: <b>v{esc(local)}</b>")
    if remote.ok:
        lines.append(f"Versión en GitHub: <b>v{esc(remote.label)}</b> ({esc(remote.sha)})")
        if remote.subject:
            lines.append(f"Último commit: <i>{esc(remote.subject)}</i>")
        if updater.is_newer(remote.version, local):
            lines += ["", "⬇️ <b>Hay una actualización disponible.</b>",
                      "La instalación sustituye el código, aplica migraciones y reinicia el bot."]
        else:
            lines += ["", "✅ Estás en la última versión publicada."]
    else:
        lines.append("Versión en GitHub: <i>no disponible</i>")
        lines += ["", f"⚠️ No se pudo consultar GitHub: <i>{esc(remote.error or 'error de red')}</i>",
                  "Puedes reintentar la búsqueda o reiniciar el bot sin actualizar."]
    return "\n".join(lines)


async def _update_screen(call: CallbackQuery, bundle, state: FSMContext) -> None:
    """Pinta la pantalla de actualización sobre el mensaje actual."""
    remote = await updater.fetch_remote(bundle.settings)
    local = updater.local_version()
    available = remote.ok and updater.is_newer(remote.version, local)
    await safe_edit(call.message, _update_text(remote),
                    update_keyboard(available, remote.version))


@router.message(Command("updatebot"))
async def cmd_updatebot(message: Message, bundle, state: FSMContext):
    """/updateBot: buscar e instalar actualizaciones desde el propio bot."""
    await state.clear()
    remote = await updater.fetch_remote(bundle.settings)
    local = updater.local_version()
    available = remote.ok and updater.is_newer(remote.version, local)
    await message.answer(
        pe(_update_text(remote)),
        reply_markup=update_keyboard(available, remote.version),
    )


@router.callback_query(AdminCB.filter(F.section == "update"))
async def update_section(call: CallbackQuery, callback_data: AdminCB, bundle, state: FSMContext):
    action = callback_data.action or ""
    if action == "check":
        await state.clear()
        await call.answer("Buscando actualizaciones…")
        await _update_screen(call, bundle, state)
        return
    if action == "install":
        remote = await updater.fetch_remote(bundle.settings)
        if not remote.ok or not updater.is_newer(remote.version, updater.local_version()):
            await call.answer("No hay actualización disponible", show_alert=True)
            await _update_screen(call, bundle, state)
            return
        await call.answer()
        text = (
            "⬇️ <b>Instalar actualización</b>\n\n"
            f"Se instalará <b>v{esc(remote.version)}</b> ({esc(remote.sha)}).\n\n"
            "· El código (app/, alembic/) se sustituye por el nuevo.\n"
            "· Se instalan dependencias nuevas y se aplican migraciones.\n"
            "· El bot se reinicia solo (~10 segundos fuera de línea).\n\n"
            "El .env, la base de datos y las credenciales NO se tocan."
        )
        await safe_edit(call.message, text, update_confirm_keyboard(install=True))
        return
    if action == "go":
        await call.answer()
        await safe_edit(call.message, pe("⏳ Descargando la actualización…\n\nNo cierres el bot: puede tardar hasta dos minutos."))
        report = await updater.install(bundle.settings)
        if not report.ok:
            await safe_edit(
                call.message,
                pe("⚠️ <b>La actualización falló</b>\n\n") + esc(report.error)
                + "\n\nNo se perdió nada: los archivos se restauraron si la copia quedó a medias.",
                update_keyboard(False, ""),
            )
            return
        detalles = [
            f"Versión instalada: <b>v{esc(report.new_version)}</b> (antes v{esc(report.old_version)})",
            "📦 Dependencias: " + ("✅ actualizadas" if report.pip_ok else f"⚠️ revisar log ({esc(report.pip_detail[:120])})"),
            "🗃 Migraciones: " + ("✅ aplicadas" if report.alembic_ok else f"⚠️ revisar log ({esc(report.alembic_detail[:120])})"),
        ]
        await safe_edit(
            call.message,
            pe("✅ <b>Actualización completada</b>\n\n" + "\n".join(detalles)
               + "\n\n♻️ Reiniciando el bot ahora… estará de vuelta en unos segundos."),
        )
        await state.clear()
        await asyncio.sleep(2)
        updater.restart_process()
        return
    if action == "restart":
        await call.answer()
        await safe_edit(
            call.message,
            pe("🛑 <b>Reiniciar el bot</b>\n\nEl proceso se reinicia con el código ya instalado "
               "(sin actualizar desde GitHub). El bot queda ~10 segundos fuera de línea.\n\n¿Continuar?"),
            update_confirm_keyboard(install=False),
        )
        return
    if action == "restart_go":
        await call.answer()
        await safe_edit(call.message, pe("♻️ Reiniciando el bot… estará de vuelta en unos segundos."))
        await state.clear()
        await asyncio.sleep(2)
        updater.restart_process()
        return
    await state.clear()
    await _update_screen(call, bundle, state)
    await call.answer()
