"""«Mis productos»: entregas de pedidos completados y generación de líneas."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.keyboards import DelivCB, MenuCB, back_home, generate_country_keyboard, kb, btn
from app.bot.states import DeliveryStates
from app.bot.utils import esc, fmt_delivery, fmt_lines, safe_edit

router = Router(name="products")


@router.callback_query(MenuCB.filter(F.action == "products"))
async def my_products(call: CallbackQuery, bundle, user):
    orders = await bundle.orders.completed_with_deliveries(user.id, limit=5)
    if not orders:
        await safe_edit(
            call.message,
            "Aún no tienes productos entregados.\nCuando completes una compra aparecerán aquí.",
            reply_markup=back_home(),
        )
        await call.answer()
        return
    rows = [[btn(f"📦 Pedido {esc(o.number)}", DelivCB(action="show", order_id=o.id).pack())] for o in orders]
    rows.append([btn("🏠 Menú", MenuCB(action="home").pack())])
    await safe_edit(call.message, "<b>Tus productos</b>", kb(rows))
    await call.answer()


@router.callback_query(DelivCB.filter(F.action == "show"))
async def show_delivery(call: CallbackQuery, callback_data: DelivCB, bundle, user):
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is None:
        await call.answer("Pedido no encontrado.", show_alert=True)
        return
    result = bundle.secret_box.unseal(order.result)
    rows = [[btn("🏠 Menú", MenuCB(action="home").pack())]]
    if result and result.get("kind") == "plan" and result.get("plan_id"):
        rows.insert(0, [btn("🔑 Generar líneas de proxy", DelivCB(action="gen_country", order_id=order.id).pack())])
    await safe_edit(call.message, fmt_delivery(order, result), kb(rows))
    await call.answer()


@router.callback_query(DelivCB.filter(F.action == "gen_country"))
async def gen_pick_country(call: CallbackQuery, callback_data: DelivCB, bundle, user, state: FSMContext):
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is None:
        await call.answer("Pedido no encontrado.", show_alert=True)
        return
    if not callback_data.arg:
        await safe_edit(call.message, "<b>Elige el país de las líneas</b>", generate_country_keyboard(order.id))
        await call.answer()
        return
    await state.update_data(gen_order_id=order.id, gen_country=callback_data.arg)
    await state.set_state(DeliveryStates.waiting_count)
    await safe_edit(
        call.message,
        f"<b>Líneas para {esc(callback_data.arg)}</b>\nEscribe cuántas líneas quieres (1-20).",
        reply_markup=None,
    )
    await call.answer()


@router.message(DeliveryStates.waiting_count, F.text)
async def gen_count(message: Message, bundle, user, state: FSMContext):
    data = await state.get_data()
    order_id = data.get("gen_order_id")
    country = data.get("gen_country")
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 20):
        await message.answer("Escribe un número entre 1 y 20.")
        return
    if not order_id or not country:
        await state.clear()
        await message.answer("Sesión de generación expirada. Repite desde «Mis productos».")
        return
    order = await bundle.orders.get_for_user(user.id, int(order_id))
    if order is None or order.status != "completed":
        await state.clear()
        await message.answer("El pedido no está disponible para generar líneas.")
        return
    result = bundle.secret_box.unseal(order.result) or {}
    plan_id = result.get("plan_id")
    if not plan_id:
        await state.clear()
        await message.answer("El plan aún no está listo; intenta en unos minutos.")
        return
    try:
        generated = await bundle.orders.generate_lines(order, plan_id, country, int(raw), sticky_minutes=10)
    except Exception as exc:  # HProxyError u otros fallos del proveedor
        await message.answer(f"⚠️ No se pudieron generar las líneas: {esc(str(exc))[:300]}")
        return
    await state.clear()
    await message.answer(fmt_lines(generated.get("lines") or [], country))
    await message.answer(
        "Puedes generar líneas nuevas cuando quieras desde «Mis productos».", reply_markup=back_home()
    )
