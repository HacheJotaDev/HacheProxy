"""«Mis proxies»: entregas de pedidos completados y generación de líneas.

v1.6.11 — entrega 100% por botones y STATELESS (contrato oficial de
POST /plans/{id}/generate):
- Paso 1 «Tipo de líneas»: 🔄 Rotativa (sin país: rotación global) o
  🌍 Por país (rejilla de países).
- Paso 2 «Comportamiento de la IP»: 🔄 IP cambiante (sin stickyMinutes)
  o 📌 IP fija (con stickyMinutes). Antes el bot enviaba SIEMPRE
  stickyMinutes=10: ninguna línea «rotativa» rotaba de verdad.
- Paso 3 «Cantidad»: presets 1–20 por botones. Se ELIMINA la entrada
  manual por teclado (antes «Escribe cuántas líneas quieres (1–20)»).
- Todo el contexto viaja en callback_data: sin FSM que caduque a mitad
  de flujo y sin sesiones huérfanas tras un reinicio.

v1.1:
- El flujo de generación de líneas valida que el pedido siga siendo del
  usuario y esté completado.
- El historial de generaciones dentro de la entrega se acota a las últimas 20
  (el blob JSON crecía sin límite con el uso, BUG-116).
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from app.bot.keyboards import (
    DelivCB,
    MenuCB,
    delivery_count_keyboard,
    delivery_entry_keyboard,
    delivery_keyboard,
    delivery_sticky_keyboard,
    generate_country_keyboard,
    kb,
    btn,
)
from app.bot.utils import esc, fmt_delivery, fmt_lines, safe_edit

router = Router(name="products")

# Límites del contrato de generación (count 1–5000 según producto; el bot
# ofrece presets conservadores para el cliente final).
MIN_LINES, MAX_LINES = 1, 20


@router.callback_query(MenuCB.filter(F.action == "products"))
async def my_products(call: CallbackQuery, bundle, user):
    orders = await bundle.orders.completed_with_deliveries(user.id, limit=5)
    if not orders:
        await safe_edit(
            call.message,
            "<b>🛡 Mis proxies</b>\n\n"
            "Aún no tienes proxies. Cuando completes una compra aparecerán "
            "aquí, listos para usar.",
            reply_markup=kb([[btn("🛒 Comprar proxies", MenuCB(action="buy").pack())], [btn("« Volver al menú", MenuCB(action="home").pack())]]),
        )
        await call.answer()
        return
    rows = [[btn(f"🛡 {esc(o.number)}", DelivCB(action="show", order_id=o.id).pack())] for o in orders]
    rows.append([btn("« Volver al menú", MenuCB(action="home").pack())])
    await safe_edit(
        call.message,
        "<b>🛡 Mis proxies</b>\n\nSelecciona un pedido para ver su entrega:",
        kb(rows),
    )
    await call.answer()


@router.callback_query(DelivCB.filter(F.action == "show"))
async def show_delivery(call: CallbackQuery, callback_data: DelivCB, bundle, user):
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is None:
        await call.answer("El pedido no se encontró o ya no es tuyo.", show_alert=True)
        return
    result = bundle.secret_box.unseal(order.result)
    has_plan = bool(result and result.get("kind") == "plan" and result.get("plan_id"))
    await safe_edit(call.message, fmt_delivery(order, result), delivery_keyboard(order.id, has_plan))
    await call.answer()


# ------------------------------------------------- flujo de generación (stateless)


async def _load_generation_order(bundle, user, order_id: int):
    order = await bundle.orders.get_for_user(user.id, order_id)
    if order is None or order.status != "completed":
        return None, "El pedido ya no está disponible para generar líneas."
    result = bundle.secret_box.unseal(order.result) or {}
    plan_id = result.get("plan_id")
    if not plan_id:
        return None, "El plan aún no está listo; inténtalo en unos minutos."
    return (order, plan_id), None


@router.callback_query(DelivCB.filter(F.action == "entry"))
async def gen_entry(call: CallbackQuery, callback_data: DelivCB, bundle, user):
    """Paso 1 · tipo de líneas: rotación global o por país."""
    loaded = await _load_generation_order(bundle, user, callback_data.order_id)
    if loaded[0] is None:
        await call.answer(loaded[1], show_alert=True)
        return
    await safe_edit(
        call.message,
        "<b>🔑 Generar líneas de proxy</b>\n\n"
        "¿Cómo quieres tus líneas?\n\n"
        "🔄 <b>Rotativa</b> — la IP cambia en cada petición, sin país fijo "
        "(navegación general, scrapers, máxima variedad).\n\n"
        "🌍 <b>Por país</b> — IPs de un país concreto (cuentas, sesiones "
        "locales o contenido de una región).",
        delivery_entry_keyboard(callback_data.order_id),
    )
    await call.answer()


@router.callback_query(DelivCB.filter(F.action == "mode"))
async def gen_mode(call: CallbackQuery, callback_data: DelivCB, bundle, user):
    """Paso 1 elegido: «rot» va directo a sesión; «country» muestra la rejilla."""
    if callback_data.arg not in {"rot", "country"}:
        await call.answer("Opción no válida; empieza de nuevo.", show_alert=True)
        return
    loaded = await _load_generation_order(bundle, user, callback_data.order_id)
    if loaded[0] is None:
        await call.answer(loaded[1], show_alert=True)
        return
    if callback_data.arg == "rot":
        await safe_edit(
            call.message,
            "<b>⚙️ Comportamiento de la IP</b>\n\n"
            "🔄 <b>IP cambiante</b> — cada petición sale por una IP distinta.\n\n"
            "📌 <b>IP fija</b> — la línea conserva la MISMA IP (ideal para "
            "login, carrito o sesiones).",
            delivery_sticky_keyboard(callback_data.order_id, mode="rot"),
        )
        await call.answer()
        return
    await safe_edit(
        call.message,
        "<b>🌍 Elige el país</b>\n\nLas líneas usarán IPs exclusivamente de ese país:",
        generate_country_keyboard(callback_data.order_id),
    )
    await call.answer()


@router.callback_query(DelivCB.filter(F.action == "country"))
async def gen_country(call: CallbackQuery, callback_data: DelivCB, bundle, user):
    """Paso 2 (modo país): país elegido → pantalla de comportamiento de IP."""
    mode, _, code = callback_data.arg.partition(".")
    code = code.strip().upper()
    if mode != "country" or not code.isalpha() or not (2 <= len(code) <= 3):
        await call.answer("País no válido; elige de nuevo.", show_alert=True)
        return
    loaded = await _load_generation_order(bundle, user, callback_data.order_id)
    if loaded[0] is None:
        await call.answer(loaded[1], show_alert=True)
        return
    await safe_edit(
        call.message,
        f"<b>⚙️ Comportamiento de la IP</b>\n\nPaís: <b>{esc(code)}</b>\n\n"
        "🔄 <b>IP cambiante</b> — cada petición sale por una IP distinta.\n\n"
        "📌 <b>IP fija</b> — la línea conserva la MISMA IP (ideal para "
        "login, carrito o sesiones).",
        delivery_sticky_keyboard(callback_data.order_id, mode="country", country=code),
    )
    await call.answer()


@router.callback_query(DelivCB.filter(F.action == "sticky"))
async def gen_sticky(call: CallbackQuery, callback_data: DelivCB, bundle, user):
    """Paso 2/3 elegido: comportamiento de la IP → pantalla de cantidad."""
    mode, country, sticky, _ = _parse_ctx(callback_data.arg)
    if mode not in {"rot", "country"} or sticky not in {"rot", "fix"}:
        await call.answer("Opción no válida; empieza de nuevo.", show_alert=True)
        return
    loaded = await _load_generation_order(bundle, user, callback_data.order_id)
    if loaded[0] is None:
        await call.answer(loaded[1], show_alert=True)
        return
    where = f"País: <b>{esc(country)}</b>\n" if country else ""
    await safe_edit(
        call.message,
        "<b>🔢 ¿Cuántas líneas?</b>\n\n"
        f"{where}"
        "Generar es <b>gratis</b> y puedes repetirlo cuando quieras: el "
        "tráfico solo se consume al usar las líneas.",
        delivery_count_keyboard(callback_data.order_id, mode=mode, country=country, sticky=sticky),
    )
    await call.answer()


@router.callback_query(DelivCB.filter(F.action == "count"))
async def gen_generate(call: CallbackQuery, callback_data: DelivCB, bundle, user, state: FSMContext):
    """Paso final: genera las líneas con el contexto del callback."""
    mode, country, sticky, raw_count = _parse_ctx(callback_data.arg, with_count=True)
    if mode not in {"rot", "country"} or sticky not in {"rot", "fix"}:
        await call.answer("Configuración no válida; empieza de nuevo.", show_alert=True)
        return
    if not raw_count or not raw_count.isdigit() or not (MIN_LINES <= int(raw_count) <= MAX_LINES):
        await call.answer("Cantidad no válida; elige de nuevo.", show_alert=True)
        return
    count = int(raw_count)
    loaded = await _load_generation_order(bundle, user, callback_data.order_id)
    if loaded[0] is None:
        await call.answer(loaded[1], show_alert=True)
        return
    (order, plan_id) = loaded[0]
    await call.answer("Generando líneas…")
    try:
        # Contrato oficial: rotativa → sin stickyMinutes; fija → con.
        # Rotación global → sin country; por país → con country.
        generated = await bundle.orders.generate_lines(
            order, plan_id, country or None, count,
            sticky_minutes=10 if sticky == "fix" else None,
        )
    except Exception as exc:  # fallo de aprovisionamiento: el cliente jamás ve el detalle
        # v1.8.4 (marca blanca): la causa técnica va al panel del administrador;
        # al cliente un texto de tienda oficial sin detalle interno.
        await bundle.notifier.admin_alert(
            f"⚠️ Líneas no generadas en el pedido {order.number}: {exc}"
        )
        await safe_edit(
            call.message,
            "⚠️ No se pudieron generar las líneas ahora mismo. "
            "Tus proxies están a salvo: inténtalo de nuevo en unos minutos.",
            reply_markup=delivery_keyboard(order.id, has_plan=True),
        )
        return
    await state.clear()
    label = country if country else "rotativa"
    sticky_note = "IP fija" if sticky == "fix" else "IP cambiante"
    await safe_edit(
        call.message,
        fmt_lines(generated.get("lines") or [], label, sticky_note),
        delivery_keyboard(order.id, has_plan=True),
    )


def _parse_ctx(arg: str, with_count: bool = False):
    """Parsea "modo.país.sesion[.cantidad]" del callback de entrega."""
    parts = (arg or "").split(".")
    while len(parts) < 4:
        parts.append("")
    mode, country, sticky = parts[0], parts[1], parts[2]
    count = parts[3] if with_count else ""
    return mode, country, sticky, count
