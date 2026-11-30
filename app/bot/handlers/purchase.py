"""Flujo comercial de compra: catálogo → cantidad → cotización → aceptación de
condiciones → pedido → factura NOWPayments → verificación de pago."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.keyboards import (
    ConfCB,
    MenuCB,
    OptCB,
    PayCB,
    ProdCB,
    QtyCB,
    CatCB,
    PERIODS,
    confirm_keyboard,
    country_keyboard,
    currency_keyboard,
    invoice_keyboard,
    main_menu,
    period_keyboard,
    product_card_keyboard,
    products_keyboard,
    quantity_keyboard,
    categories_keyboard,
)
from app.bot.states import PurchaseStates
from app.bot.utils import esc, fmt_order, fmt_quote, fmt_product_card, safe_edit
from app.db.models import Order, Product
from app.logging_setup import get_logger
from app.money import fmt_usd
from app.services.orders import LimitsExceeded, OrderError, QuantityError
from app.services.pricing import BelowMinProfit, PricingError
from app.services.payments import MinAmountError, PaymentError

logger = get_logger(__name__)

router = Router(name="purchase")

# Países/periodos de respaldo si el proveedor no responde /product_options
FALLBACK_COUNTRIES = ["USA", "DEU", "GBR", "FRA", "ESP", "BRA"]
FALLBACK_PERIODS = [30, 60, 90, 180, 365]


def _suspended_guard(user) -> str | None:
    if user.status == "suspended":
        return texts.SUSPENDED_TEXT.format(reason=esc(user.suspension_reason or "violación de las condiciones"))
    return None


# ---------------------------------------------------------------- catálogo


@router.callback_query(CatCB.filter(F.action == "list"))
async def show_products(call: CallbackQuery, callback_data: CatCB, bundle):
    products = await bundle.catalog.list_sellable(callback_data.category)
    if not products:
        await safe_edit(call.message, texts.NOT_AVAILABLE, reply_markup=None)
        await call.answer()
        return
    await safe_edit(
        call.message,
        f"<b>Productos disponibles</b> — {esc(callback_data.category)}",
        products_keyboard(products, callback_data.category),
    )
    await call.answer()


@router.callback_query(MenuCB.filter(F.action == "buy"))
async def show_categories(call: CallbackQuery, bundle, user):
    suspended = _suspended_guard(user)
    if suspended:
        await safe_edit(call.message, suspended, reply_markup=None)
        await call.answer()
        return
    categories = await bundle.catalog.enabled_categories()
    if not categories:
        await safe_edit(
            call.message,
            "El catálogo se está preparando. No hay productos habilitados todavía.",
            reply_markup=None,
        )
        await call.answer()
        return
    await safe_edit(call.message, "<b>Elige una categoría</b>", categories_keyboard(categories))
    await call.answer()


@router.callback_query(ProdCB.filter(F.action == "card"))
async def product_card(call: CallbackQuery, callback_data: ProdCB, bundle):
    product = await bundle.catalog.get(callback_data.product_id)
    if product is None or not product.enabled or not product.available:
        await safe_edit(call.message, texts.NOT_AVAILABLE, reply_markup=None)
        await call.answer()
        return
    has_options = product.shape == "per_ip"
    await safe_edit(
        call.message, fmt_product_card(product), product_card_keyboard(product, has_options)
    )
    await call.answer()


# ---------------------------------------------------------------- opciones per-IP


@router.callback_query(OptCB.filter(F.action == "country"))
async def pick_country(call: CallbackQuery, callback_data: OptCB, bundle):
    product = await bundle.catalog.get(callback_data.product_id)
    if product is None:
        await call.answer(texts.NOT_AVAILABLE, show_alert=True)
        return
    countries = FALLBACK_COUNTRIES
    try:
        opts = await bundle.hproxy.product_options(product.provider_product_id)
        raw = opts.get("countries") if isinstance(opts, dict) else None
        if raw:
            countries = [str(c) for c in raw][:15]
    except Exception:
        pass
    await safe_edit(call.message, f"<b>País para {esc(product.name)}</b>", country_keyboard(product.id, countries))
    await call.answer()


@router.callback_query(OptCB.filter(F.action == "period"))
async def pick_period(call: CallbackQuery, callback_data: OptCB, bundle, state: FSMContext):
    country, _, days = callback_data.arg.partition(":")
    product = await bundle.catalog.get(callback_data.product_id)
    periods = list(PERIODS)
    try:
        opts = await bundle.hproxy.product_options(product.provider_product_id)
        raw = opts.get("periods") if isinstance(opts, dict) else None
        if raw:
            periods = [int(d) for d in raw][:8]
    except Exception:
        pass
    await state.update_data(
        sel={
            "product_id": product.id,
            "qty": product.min_quantity,
            "country": country,
            "period_days": int(days) if days.isdigit() else None,
        }
    )
    await safe_edit(call.message, "<b>Periodo de alquiler</b>", period_keyboard(product.id, country, periods))
    await call.answer()


# ---------------------------------------------------------------- cantidad


@router.callback_query(QtyCB.filter(F.action.in_({"inc", "dec", "min", "max", "next"})))
async def quantity_action(call: CallbackQuery, callback_data: QtyCB, bundle, state: FSMContext):
    product = await bundle.catalog.get(callback_data.product_id)
    if product is None:
        await call.answer(texts.NOT_AVAILABLE, show_alert=True)
        return
    data = await state.get_data()
    sel = data.get("sel") or {}
    if sel.get("product_id") != product.id:
        sel = {"product_id": product.id, "qty": callback_data.value, "country": None, "period_days": None}
    qty = callback_data.value if callback_data.action != "next" else int(sel.get("qty") or callback_data.value)
    if callback_data.action == "max" and product.max_quantity:
        qty = product.max_quantity
    if callback_data.action == "min":
        qty = product.min_quantity
    sel.update({"product_id": product.id, "qty": qty})

    if callback_data.action == "next":
        await state.set_state(PurchaseStates.waiting_quantity)
        await state.update_data(sel=sel)
        await _quote_and_confirm(call, bundle, state, product, sel)
        return

    await state.set_state(PurchaseStates.waiting_quantity)
    await state.update_data(sel=sel)
    await safe_edit(
        call.message,
        f"Cantidad para <b>{esc(product.name or product.provider_product_id)}</b>.\n"
        "Escribe un número o usa los botones.",
        quantity_keyboard(product.id, qty, product.min_quantity, product.max_quantity, product.unit),
    )
    await call.answer()


@router.message(PurchaseStates.waiting_quantity, F.text)
async def manual_quantity(message: Message, state: FSMContext, bundle):
    data = await state.get_data()
    sel = data.get("sel") or {}
    product = await bundle.catalog.get(int(sel.get("product_id") or 0))
    if product is None:
        await message.answer(texts.ERROR_GENERIC)
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer(f"Escribe un número de {esc(product.unit)} entre {product.min_quantity} y "
                             f"{product.max_quantity or 'sin límite'}.")
        return
    try:
        product_check = product
        from app.services.orders import OrderService

        OrderService.validate_quantity(product_check, int(raw))
    except QuantityError as exc:
        await message.answer(f"⛔ {esc(str(exc))}")
        return
    sel["qty"] = int(raw)
    await state.update_data(sel=sel)
    quote, _ = await bundle.orders.quote_order(
        product, int(raw), country=sel.get("country"), period_days=sel.get("period_days")
    )
    version = await bundle.settings_svc.get_terms_version()
    await message.answer(
        fmt_quote(quote, product.name or product.provider_product_id, version),
        reply_markup=confirm_keyboard(product.id),
    )


async def _quote_and_confirm(call: CallbackQuery, bundle, state: FSMContext, product: Product, sel: dict) -> None:
    try:
        quote, _ = await bundle.orders.quote_order(
            product, int(sel["qty"]), country=sel.get("country"), period_days=sel.get("period_days")
        )
    except BelowMinProfit as exc:
        await bundle.notifier.admin_alert(f"⚠️ Cotización rechazada por rentabilidad: {exc}")
        await safe_edit(call.message, "Este producto no tiene precio de venta configurado. Intenta más tarde.")
        await call.answer()
        return
    except (QuantityError, PricingError) as exc:
        await safe_edit(call.message, f"⛔ {esc(str(exc))}")
        await call.answer()
        return
    version = await bundle.settings_svc.get_terms_version()
    await safe_edit(
        call.message,
        fmt_quote(quote, product.name or product.provider_product_id, version),
        confirm_keyboard(product.id),
    )
    await call.answer()


# ---------------------------------------------------------------- aceptación y factura


@router.callback_query(ConfCB.filter(F.action == "cancel"))
async def cancel_purchase(call: CallbackQuery, state: FSMContext, user):
    await state.clear()
    await safe_edit(call.message, "Compra cancelada.", main_menu(user.role == "admin"))
    await call.answer()


@router.callback_query(ConfCB.filter(F.action == "accept"))
async def accept_terms(call: CallbackQuery, callback_data: ConfCB, bundle, user, state: FSMContext):
    suspended = _suspended_guard(user)
    if suspended:
        await safe_edit(call.message, suspended, reply_markup=None)
        await call.answer()
        return
    data = await state.get_data()
    sel = data.get("sel") or {}
    if sel.get("product_id") != callback_data.product_id:
        await safe_edit(call.message, "La selección expiró. Vuelve a empezar desde «Comprar proxies».")
        await call.answer()
        return
    product = await bundle.catalog.get(int(sel["product_id"]))
    if product is None or not product.enabled:
        await safe_edit(call.message, texts.NOT_AVAILABLE)
        await call.answer()
        return

    currencies = await bundle.settings_svc.get_enabled_currencies()
    if currencies:
        await state.update_data(sel=sel)
        await state.set_state(PurchaseStates.waiting_currency)
        await safe_edit(call.message, "<b>Elige la criptomoneda de pago</b>", currency_keyboard(product.id, currencies))
        await call.answer()
        return
    await _create_order_and_invoice(call, bundle, state, user, product, sel, None)


@router.callback_query(OptCB.filter(F.action == "currency"))
async def currency_chosen(call: CallbackQuery, callback_data: OptCB, bundle, user, state: FSMContext):
    data = await state.get_data()
    sel = data.get("sel") or {}
    if sel.get("product_id") != callback_data.product_id:
        await safe_edit(call.message, "La selección expiró. Vuelve a empezar desde «Comprar proxies».")
        await call.answer()
        return
    product = await bundle.catalog.get(int(sel["product_id"]))
    pay_currency = None if callback_data.arg == "auto" else callback_data.arg
    await _create_order_and_invoice(call, bundle, state, user, product, sel, pay_currency)


async def _create_order_and_invoice(
    call: CallbackQuery, bundle, state: FSMContext, user, product: Product, sel: dict, pay_currency: str | None
) -> None:
    try:
        from app.services.users import accept_terms as save_acceptance

        order, quote = await bundle.orders.create_order(
            user, product, int(sel["qty"]),
            country=sel.get("country"), period_days=sel.get("period_days"),
            terms_version=await bundle.settings_svc.get_terms_version(),
        )
        save_acceptance(bundle.session, user, order.terms_version)
        payment = await bundle.payments.create_invoice_for_order(order, pay_currency)
    except BelowMinProfit as exc:
        await bundle.notifier.admin_alert(f"⚠️ {exc}")
        await safe_edit(call.message, "Operación detenida por control de rentabilidad. Intenta más tarde.")
        await call.answer()
        return
    except LimitsExceeded as exc:
        await safe_edit(call.message, f"⛔ {esc(str(exc))}")
        await call.answer()
        return
    except QuantityError as exc:
        await safe_edit(call.message, f"⛔ {esc(str(exc))}")
        await call.answer()
        return
    except MinAmountError as exc:
        await safe_edit(call.message, f"ℹ️ {esc(str(exc))}")
        await call.answer()
        return
    except (PaymentError, OrderError) as exc:
        logger.warning("Creación de pedido/factura falló: %s", exc)
        await safe_edit(call.message, texts.ERROR_GENERIC)
        await call.answer()
        return
    except Exception:
        logger.exception("Error inesperado al crear pedido")
        await safe_edit(call.message, texts.ERROR_GENERIC)
        await call.answer()
        return

    await state.clear()
    note = f"\n\n<i>{texts.LIVE_DISABLED_NOTE}</i>" if not await bundle.settings_svc.get_live_orders_enabled() else ""
    text = (
        f"{fmt_order(order)}\n"
        f"\n💳 <b>Factura generada</b>\n"
        f"Importe: <b>{fmt_usd(int(payment.price_amount_usd_cents))}</b>"
        + (f" en <b>{esc(payment.pay_currency).upper()}</b>" if payment.pay_currency else "")
        + f"\n\n<a href=\"{esc(payment.invoice_url)}\">➡️ Abrir página de pago</a>\n"
        "El pago se verifica automáticamente con NOWPayments (webhook firmado y consulta oficial). "
        "No enviamos ni necesitamos capturas de pantalla."
        + note
    )
    await safe_edit(call.message, text, invoice_keyboard(order.id, payment.invoice_url))
    await call.answer()


# ---------------------------------------------------------------- estado de pago


@router.callback_query(PayCB.filter(F.action == "check"))
async def check_payment(call: CallbackQuery, callback_data: PayCB, bundle, user):
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is None:
        await call.answer("Pedido no encontrado.", show_alert=True)
        return
    await call.answer("Consultando NOWPayments…")
    outcome = await bundle.payments.check_order_payment(order)
    # recarga la orden por si cambió de estado
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    status_note = {
        "paid": "✅ Pago verificado. Tu pedido continúa el proceso.",
        "partial": "⚠️ Pago parcial detectado: en revisión.",
        "cancelled": "ℹ️ El pago expiró o falló. Puedes crear un pedido nuevo.",
        "refunded": "↩️ Pago reembolsado.",
        "sin_factura": "ℹ️ Este pedido no tiene factura asociada.",
        "error_verificacion": "⚠️ No se pudo verificar ahora; intenta más tarde.",
    }.get(outcome, f"Estado actual: {esc(order.status)}")
    await safe_edit(call.message, f"{fmt_order(order)}\n\n{status_note}", order_status_kb(order.id))


def order_status_kb(order_id: int):
    from app.bot.keyboards import order_status_keyboard

    return order_status_keyboard(order_id)


@router.callback_query(PayCB.filter(F.action == "cancel"))
async def cancel_order(call: CallbackQuery, callback_data: PayCB, bundle, user):
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is None:
        await call.answer("Pedido no encontrado.", show_alert=True)
        return
    ok = await bundle.orders.cancel_pending(order, "Cancelado por el usuario.", actor="client")
    await call.answer("Pedido cancelado." if ok else "El pedido ya no puede cancelarse en este estado.",
                      show_alert=True)
    await safe_edit(call.message, fmt_order(order), reply_markup=None)


@router.callback_query(F.data == "noop")
async def noop(call: CallbackQuery):
    await call.answer()
