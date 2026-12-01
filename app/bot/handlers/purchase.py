"""Flujo comercial de compra: catálogo → cantidad → cotización → pedido →
factura NOWPayments → verificación de pago.

v1.6.11 — todo por botones:
- La cantidad se elige SOLO con botones (paquetes predefinidos + pasos −/+).
  Se ELIMINA la entrada manual por teclado: si el usuario escribe texto durante
  la selección recibe una guía amable y la pantalla sigue intacta.

v1.1 (correcciones de auditoría):
- pick_period ya no revienta si el producto desapareció (guard de None, BUG-103)
  y valida el periodo elegido antes de guardarlo en FSM.
- Las selecciones caducadas muestran salida al menú (antes pantalla sin
  botones, BUG-110).
- Todas las pantallas del flujo tienen cancelación explícita y retorno.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.emojis import pe
from app.bot.keyboards import (
    CatCB,
    ConfCB,
    MenuCB,
    OptCB,
    PayCB,
    ProdCB,
    QtyCB,
    PERIODS,
    back_home,
    categories_keyboard,
    confirm_keyboard,
    country_keyboard,
    delivery_keyboard,
    invoice_keyboard,
    main_menu,
    order_cancelled_keyboard,
    order_status_keyboard,
    period_keyboard,
    product_card_keyboard,
    products_keyboard,
    quantity_keyboard,
)
from app.bot.states import PurchaseStates
from app.bot.utils import esc, fmt_factura, fmt_order, fmt_product_card, fmt_quote, safe_edit
from app.db.models import Product
from app.logging_setup import get_logger
from app.services.orders import LimitsExceeded, OrderError, QuantityError
from app.services.pricing import BelowMinProfit, PricingError
from app.services.payments import (
    PaymentAuthError,
    PaymentError,
    PaymentRequestError,
    PaymentsDisabledError,
    ProviderBalanceError,
)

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


@router.callback_query(MenuCB.filter(F.action == "buy"))
async def show_categories(call: CallbackQuery, bundle, user, state: FSMContext):
    await _render_categories(call, bundle, user, state)


async def _render_categories(call: CallbackQuery, bundle, user, state: FSMContext) -> None:
    """Pantalla de categorías (entrada de la compra y de «Cambiar plan»)."""
    await state.clear()
    suspended = _suspended_guard(user)
    if suspended:
        await safe_edit(call.message, suspended, reply_markup=back_home())
        await call.answer()
        return
    categories = await bundle.catalog.enabled_categories()
    if not categories:
        await safe_edit(
            call.message,
            "<b>🛒 Comprar proxies</b>\n\nEl catálogo se está preparando: aún no hay "
            "productos habilitados. Inténtalo de nuevo más tarde.",
            reply_markup=back_home(),
        )
        await call.answer()
        return
    # v1.3.1: el gate comercial apagado se anuncia ya en el catálogo (los
    # precios son reales, pero la tienda aún no acepta pagos). La rama DEMO
    # del proveedor simulado desapareció con v1.3.0: el arranque comercial
    # solo es posible en modo live.
    preactivation = (
        f"\n\n{texts.LIVE_DISABLED_NOTE}"
        if not await bundle.settings_svc.get_live_orders_enabled()
        else ""
    )
    await safe_edit(
        call.message,
        "<b>🛒 Comprar proxies</b>\n\nElige una categoría:" + preactivation,
        categories_keyboard(categories),
    )
    await call.answer()


@router.callback_query(CatCB.filter(F.action == "list"))
async def show_products(call: CallbackQuery, callback_data: CatCB, bundle):
    products = await bundle.catalog.list_sellable(callback_data.category)
    if not products:
        await safe_edit(call.message, texts.NOT_AVAILABLE, reply_markup=back_home())
        await call.answer()
        return
    await safe_edit(
        call.message,
        "<b>Productos disponibles</b>\n\nElige un producto:",
        products_keyboard(products, callback_data.category),
    )
    await call.answer()


@router.callback_query(ProdCB.filter(F.action == "card"))
async def product_card(call: CallbackQuery, callback_data: ProdCB, bundle):
    product = await bundle.catalog.get(callback_data.product_id)
    if product is None or not product.enabled or not product.available:
        await safe_edit(call.message, texts.NOT_AVAILABLE, reply_markup=back_home())
        await call.answer()
        return
    has_options = product.shape == "per_ip"
    mock = bundle.settings.hproxy_api_mode == "mock"
    # v1.6.4: precio por unidad calculado EN EL MOMENTO (rotativo): refleja
    # al instante el recargo global o el precio directo del panel.
    unit_price = await bundle.pricing.unit_price_cents(product)
    await safe_edit(
        call.message,
        fmt_product_card(product, mock=mock, unit_price_cents=unit_price),
        product_card_keyboard(product, has_options),
    )
    await call.answer()


# ---------------------------------------------------------------- opciones per-IP


@router.callback_query(OptCB.filter(F.action == "country"))
async def pick_country(call: CallbackQuery, callback_data: OptCB, bundle, state: FSMContext):
    product = await bundle.catalog.get(callback_data.product_id)
    if product is None or not product.enabled or not product.available:
        await call.answer(texts.NOT_AVAILABLE, show_alert=True)
        return
    if not callback_data.arg:
        # Entrada desde la ficha del producto: pantalla de países.
        await safe_edit(
            call.message,
            f"<b>🌍 País para {esc(product.name or product.provider_product_id)}</b>\n\nElige el país de las IPs:",
            country_keyboard(product.id, FALLBACK_COUNTRIES),
        )
        await call.answer()
        return
    # País elegido. v1.1: en 1.0.x elegir país volvía a mostrar la misma
    # pantalla de países (bucle infinito, sin forma de avanzar). Ahora avanza
    # a la pantalla de periodo.
    await state.update_data(
        sel={
            "product_id": product.id,
            "qty": product.min_quantity,
            "country": callback_data.arg,
            "period_days": None,
        }
    )
    await safe_edit(
        call.message,
        f"<b>🗓 Periodo de alquiler</b>\n\nPaís: <b>{esc(callback_data.arg)}</b>. Elige la duración:",
        period_keyboard(product.id, callback_data.arg, await _provider_periods(bundle, product)),
    )
    await call.answer()


async def _provider_periods(bundle, product) -> list[int]:
    """Periodos del proveedor o respaldo (un fallo del proveedor no rompe la pantalla)."""
    periods = list(PERIODS)
    try:
        opts = await bundle.hproxy.product_options(product.provider_product_id)
        raw = opts.get("periods") if isinstance(opts, dict) else None
        if raw:
            periods = [int(d) for d in raw][:8]
    except Exception:  # noqa: BLE001 — respaldo
        pass
    return periods


@router.callback_query(OptCB.filter(F.action == "period"))
async def pick_period(call: CallbackQuery, callback_data: OptCB, bundle, state: FSMContext):
    # v1.1 (BUG-126): el país y los días se codifican "PAIS.DIAS" (aiogram
    # prohíbe ':' dentro de los valores de callback_data).
    country, _, days = callback_data.arg.partition(".")
    product = await bundle.catalog.get(callback_data.product_id)
    if product is None or not product.enabled or not product.available:
        await call.answer(texts.NOT_AVAILABLE, show_alert=True)
        return
    if not days.isdigit():  # callback corrupto o fabricado: no guardar datos inválidos
        await call.answer("Periodo no válido; elige de nuevo.", show_alert=True)
        await safe_edit(
            call.message,
            f"<b>🌍 País para {esc(product.name or product.provider_product_id)}</b>",
            country_keyboard(product.id, FALLBACK_COUNTRIES),
        )
        return
    # Periodo elegido. v1.1: en 1.0.x elegir periodo volvía a mostrar la misma
    # pantalla de periodos (bucle infinito). Ahora avanza al selector de cantidad.
    await state.update_data(
        sel={
            "product_id": product.id,
            "qty": product.min_quantity,
            "country": country,
            "period_days": int(days),
        }
    )
    await state.set_state(PurchaseStates.waiting_quantity)
    await safe_edit(
        call.message,
        _quantity_text(product),
        quantity_keyboard(product.id, product.min_quantity, product.min_quantity, product.max_quantity, product.unit),
    )
    await call.answer()


# ---------------------------------------------------------------- cantidad


def _quantity_text(product: Product) -> str:
    """v1.6.11: sin pedir teclear — la cantidad se elige con botones."""
    return (
        "<b>🔢 Elige la cantidad</b>\n\n"
        f"Producto: <b>{esc(product.name or product.provider_product_id)}</b>\n"
        "Usa los paquetes o los pasos ➖/➕ y pulsa «Cotizar»: no hace falta "
        "escribir nada."
    )


@router.callback_query(QtyCB.filter(F.action.in_({"edit", "preset", "inc", "dec", "min", "max", "next"})))
async def quantity_action(call: CallbackQuery, callback_data: QtyCB, bundle, state: FSMContext):
    product = await bundle.catalog.get(callback_data.product_id)
    if product is None or not product.enabled or not product.available:
        await call.answer(texts.NOT_AVAILABLE, show_alert=True)
        return
    data = await state.get_data()
    sel = data.get("sel") or {}
    if sel.get("product_id") != product.id:
        # Selección nueva (entrada «Elegir cantidad»): el país/periodo solo se
        # conservan si pertenecen al mismo producto (flujo per_ip).
        sel = {"product_id": product.id, "qty": callback_data.value or product.min_quantity,
               "country": None, "period_days": None}
    qty = callback_data.value if callback_data.action != "next" else int(sel.get("qty") or callback_data.value)
    if callback_data.action == "max" and product.max_quantity:
        qty = product.max_quantity
    if callback_data.action == "min":
        qty = product.min_quantity
    sel.update({"product_id": product.id, "qty": qty})

    await state.set_state(PurchaseStates.waiting_quantity)
    await state.update_data(sel=sel)

    if callback_data.action == "next":
        await _quote_and_confirm(call, bundle, state, product, sel)
        return

    await safe_edit(
        call.message,
        _quantity_text(product),
        quantity_keyboard(product.id, qty, product.min_quantity, product.max_quantity, product.unit),
    )
    await call.answer()


@router.message(PurchaseStates.waiting_quantity, F.text, ~F.text.startswith("/"))
async def quantity_typing_guard(message: Message, state: FSMContext, bundle):
    """v1.6.11: el flujo NO acepta texto. Antes se procesaba el número tecleado;
    ahora todo va por botones y este guard re-muestra la pantalla de cantidad
    con su teclado, así el usuario nunca queda sin botones a la vista.
    v1.7.0: los comandos (/admin, /start…) ya NO quedan atrapados aquí:
    caen a sus routers correspondientes y el flujo de compra sigue vivo."""
    data = await state.get_data()
    sel = data.get("sel") or {}
    product = await bundle.catalog.get(int(sel.get("product_id") or 0))
    if product is None or not product.enabled or not product.available:
        await message.answer(texts.SELECTION_EXPIRED, reply_markup=back_home())
        return
    qty = int(sel.get("qty") or product.min_quantity)
    await message.answer(
        pe("⌨️ No hace falta escribir nada: elige la cantidad con los botones "
           "de abajo 👇"),
        reply_markup=quantity_keyboard(
            product.id, qty, product.min_quantity, product.max_quantity, product.unit
        ),
    )


@router.message(PurchaseStates.waiting_quantity, ~F.text)
async def quantity_other_guard(message: Message, state: FSMContext, bundle):
    """v1.7.0 (BUG-I): antes solo F.text tenía guard — una foto, sticker o
    nota de voz en medio de la compra se descartaba en silencio y el usuario
    quedaba sin respuesta. Ahora TODO contenido NO textual recibe la guía
    con el teclado de cantidad re-renderizado. Los comandos de texto NO se
    tocan: caen a sus routers (así /admin y /start siguen funcionando a
    mitad de flujo)."""
    data = await state.get_data()
    sel = data.get("sel") or {}
    product = await bundle.catalog.get(int(sel.get("product_id") or 0))
    if product is None or not product.enabled or not product.available:
        await message.answer(texts.SELECTION_EXPIRED, reply_markup=back_home())
        return
    qty = int(sel.get("qty") or product.min_quantity)
    await message.answer(
        pe("👆 Elige la cantidad con los botones de abajo 👇"),
        reply_markup=quantity_keyboard(
            product.id, qty, product.min_quantity, product.max_quantity, product.unit
        ),
    )


async def _quote_and_confirm(call: CallbackQuery, bundle, state: FSMContext, product: Product, sel: dict) -> None:
    try:
        quote, _ = await bundle.orders.quote_order(
            product, int(sel["qty"]), country=sel.get("country"), period_days=sel.get("period_days")
        )
    except BelowMinProfit as exc:
        await bundle.notifier.admin_alert(f"⚠️ Cotización rechazada por rentabilidad: {exc}")
        await safe_edit(call.message, "Este producto no tiene precio de venta configurado. Inténtalo más tarde.",
                        reply_markup=back_home())
        await call.answer()
        return
    except (QuantityError, PricingError) as exc:
        await safe_edit(call.message, f"⛔ {esc(str(exc))}", reply_markup=back_home())
        await call.answer()
        return
    await safe_edit(
        call.message,
        fmt_quote(quote, product.name or product.provider_product_id),
        confirm_keyboard(product.id),
    )
    await call.answer()


# ---------------------------------------------------------------- aceptación y factura


@router.callback_query(ConfCB.filter(F.action == "cancel"))
async def cancel_purchase(call: CallbackQuery, state: FSMContext, bundle, user):
    await state.clear()
    username = (bundle.settings.support_username or "").strip().lstrip("@")
    await safe_edit(
        call.message, "✕ Compra cancelada.",
        main_menu(user.role == "admin", support_username=username),
    )
    await call.answer()


@router.callback_query(ConfCB.filter(F.action == "accept"))
async def confirm_order(call: CallbackQuery, callback_data: ConfCB, bundle, user, state: FSMContext):
    """v1.6.2: «✓ Confirmar pedido» — sin pantalla de condiciones; el pedido
    sigue registrando su sello interno de versión (auditoría, invisible)."""
    suspended = _suspended_guard(user)
    if suspended:
        await safe_edit(call.message, suspended, reply_markup=back_home())
        await call.answer()
        return
    data = await state.get_data()
    sel = data.get("sel") or {}
    if sel.get("product_id") != callback_data.product_id:
        await safe_edit(call.message, texts.SELECTION_EXPIRED, reply_markup=back_home())
        await call.answer()
        return
    product = await bundle.catalog.get(int(sel["product_id"]))
    if product is None or not product.enabled or not product.available:
        await safe_edit(call.message, texts.NOT_AVAILABLE, reply_markup=back_home())
        await call.answer()
        return

    # v1.6.0: SIN selector interno de criptomonedas. La documentación
    # oficial de NOWPayments marca `pay_currency` como opcional ("If not
    # specified, can be chosen on the invoice_url"): la moneda se elige en
    # la página de la factura alojada y aquí se genera directamente la
    # factura con su enlace individual de pago («💳 Pagar ahora»).
    await _create_order_and_invoice(call, bundle, state, user, product, sel)


async def _create_order_and_invoice(
    call: CallbackQuery, bundle, state: FSMContext, user, product: Product, sel: dict
) -> None:
    from app.services.users import accept_terms as save_acceptance

    # v1.3.1: pre-activación → no se acepta ningún pago real. Se corta ANTES
    # de crear el pedido: nada queda colgado ni se genera factura alguna.
    # (El servicio vuelve a rechazarlo: defensa en profundidad.)
    if not await bundle.settings_svc.get_live_orders_enabled():
        await state.clear()
        await safe_edit(call.message, texts.STORE_PREACTIVATION, reply_markup=back_home())
        await call.answer()
        return

    order = None
    try:
        order, quote = await bundle.orders.create_order(
            user, product, int(sel["qty"]),
            country=sel.get("country"), period_days=sel.get("period_days"),
            terms_version=await bundle.settings_svc.get_terms_version(),
        )
        # v1.1 (BUG-124): la aceptación de términos es una corrutina; en 1.0.x
        # se llamaba sin await, con lo que NUNCA se guardaba en la base de datos.
        await save_acceptance(bundle.session, user, order.terms_version)
        payment = await bundle.payments.create_invoice_for_order(order)
    except BelowMinProfit as exc:
        await bundle.notifier.admin_alert(f"⚠️ {exc}")
        await safe_edit(call.message, "Operación detenida por control de rentabilidad. Inténtalo más tarde.",
                        reply_markup=back_home())
        await call.answer()
        return
    except LimitsExceeded as exc:
        await safe_edit(call.message, f"⛔ {esc(str(exc))}", reply_markup=back_home())
        await call.answer()
        return
    except QuantityError as exc:
        await safe_edit(call.message, f"⛔ {esc(str(exc))}", reply_markup=back_home())
        await call.answer()
        return
    except OrderError as exc:
        # v1.1.1: la puerta comercial (precios simulados con operaciones
        # reales) y otros rechazos del dominio llevan mensaje explícito.
        logger.warning("Pedido rechazado por el dominio: %s", exc)
        await safe_edit(call.message, f"⛔ {esc(str(exc))}", reply_markup=back_home())
        await call.answer()
        return
    except PaymentAuthError as exc:
        # v1.1.1 (ERROR-403): la pasarela rechazó la autenticación (p. ej. una
        # clave del panel comercial enviada al entorno sandbox). El pedido NO
        # se queda colgado: se cancela, el cliente recibe un mensaje claro y
        # el admin un diagnóstico técnico SIN credenciales.
        await _abort_order_after_invoice_failure(
            bundle, order, user,
            admin_detail=(
                f"HTTP {exc.status_code} al crear la factura · entorno configurado: "
                f"{exc.environment}. La clave API puede pertenecer a otro entorno de "
                "NOWPayments (revisa NOWPAYMENTS_SANDBOX y verifica con "
                "Mantenimiento → Probar credenciales)."
            ),
        )
        await state.clear()
        await safe_edit(call.message, texts.PAYMENT_GATEWAY_UNAVAILABLE, reply_markup=back_home())
        await call.answer()
        return
    except PaymentsDisabledError:
        # v1.3.1: el gate se apagó entre pantalla y confirmación: sin pago,
        # pedido cancelado (defensa en profundidad del bloqueo de arriba).
        await _abort_order_after_invoice_failure(
            bundle, order, user,
            admin_detail="Pago bloqueado: tienda en pre-activación (LIVE_ORDERS_ENABLED=false).",
        )
        await state.clear()
        await safe_edit(call.message, texts.STORE_PREACTIVATION, reply_markup=back_home())
        await call.answer()
        return
    except ProviderBalanceError as exc:
        # v1.3.1: el proveedor no respalda el pedido (saldo insuficiente o no
        # verificable): sin factura, pedido cancelado, nada cobrado.
        logger.warning("Factura bloqueada por el proveedor: %s", exc)
        await _abort_order_after_invoice_failure(
            bundle, order, user,
            admin_detail=f"Factura bloqueada por saldo/verificación del proveedor: {esc(str(exc))}",
        )
        await state.clear()
        await safe_edit(call.message, texts.PROVIDER_UNAVAILABLE, reply_markup=back_home())
        await call.answer()
        return
    except PaymentRequestError as exc:
        # v1.6.1: 4xx de la pasarela = SOLICITUD inválida (p. ej. un campo no
        # admitido), no una caída: mensaje preciso al cliente (nada de
        # «pasarela no disponible») y causa exacta al admin.
        logger.warning("Factura rechazada por solicitud inválida: %s", exc)
        await _abort_order_after_invoice_failure(
            bundle, order, user,
            admin_detail=f"SOLICITUD inválida (HTTP {exc.status_code}) al crear la factura: {exc}",
        )
        await state.clear()
        await safe_edit(call.message, texts.PAYMENT_REQUEST_INVALID, reply_markup=back_home())
        await call.answer()
        return
    except PaymentError as exc:
        # v1.1.1: cualquier otro rechazo de la pasarela sigue la misma regla:
        # ningún pedido queda en awaiting_payment sin factura.
        logger.warning("Factura rechazada por la pasarela: %s", exc)
        await _abort_order_after_invoice_failure(
            bundle, order, user,
            admin_detail=f"La pasarela rechazó la factura: {esc(str(exc))}",
        )
        await state.clear()
        await safe_edit(call.message, texts.PAYMENT_GATEWAY_UNAVAILABLE, reply_markup=back_home())
        await call.answer()
        return
    except Exception:
        logger.exception("Error inesperado al crear pedido")
        await _abort_order_after_invoice_failure(
            bundle, order, user, admin_detail="Error inesperado durante la facturación (ver logs)."
        )
        await state.clear()
        await safe_edit(call.message, texts.ERROR_GENERIC, reply_markup=back_home())
        await call.answer()
        return

    await state.clear()
    # v1.5.0: factura estilo BotUlp — producto, cantidad e importe, con la
    # nota de verificación y la distribución de botones de la captura.
    product_row = await bundle.catalog.get(order.product_id)
    name = (product_row.name or product_row.provider_product_id) if product_row else order.provider_product_id
    await safe_edit(
        call.message,
        fmt_factura(order, payment, product_name=name),
        invoice_keyboard(order.id, payment.invoice_url),
    )
    await call.answer()


async def _abort_order_after_invoice_failure(bundle, order, user, admin_detail: str) -> None:
    """v1.1.1 (ERROR-403): una factura que no se pudo crear NO deja el pedido
    colgado. Se cancela (transición atómica awaiting_payment → cancelled),
    se registra en auditoría y el admin recibe un diagnóstico sanitizado.

    Nunca se incluyen claves ni credenciales en el detalle: solo el número
    de pedido, el estado y la pista de corrección.
    """
    if order is None:
        return
    from app.services import audit

    cancelled = await bundle.orders.cancel_pending(
        order, "Factura rechazada por la pasarela de pagos.", actor="system"
    )
    await audit.log(
        bundle.session, "order.aborted_invoice_failure",
        actor_type="system", entity_type="order", entity_id=order.id,
        data={"cancelled": bool(cancelled)},
    )
    # v1.6.1: el notificador envía TEXTO PLANO (sin parse_mode): las
    # etiquetas HTML se verían literalmente. Sin <b>, sin esc() de HTML.
    detail = admin_detail[:500]
    await bundle.notifier.admin_alert(
        f"⚠️ Factura rechazada por NOWPayments en el pedido {order.number} "
        f"de @{user.username or user.telegram_id}.\n"
        f"{detail}\n"
        "El pedido quedó cancelado y el cliente fue informado; nada se ha cobrado."
    )


# ---------------------------------------------------------------- estado de pago


@router.callback_query(PayCB.filter(F.action == "check"))
async def check_payment(call: CallbackQuery, callback_data: PayCB, bundle, user):
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is None:
        await call.answer("El pedido no se encontró o ya no es tuyo.", show_alert=True)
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
        # v1.6.6 (BUG-03): este mensaje SOLO corresponde a una consulta EXITOSA
        # sin actividad de pago. Un fallo de la pasarela tiene su propio texto.
        "sin_payment_id": "⏳ Todavía no consta actividad de pago. Si ya pagaste, "
                          "inténtalo de nuevo en unos minutos: la actualización "
                          "llega en cuanto el proveedor detecta la transacción.",
        # v1.6.6 (BUG-03): un fallo de comunicación (401 sin JWT, 429, red,
        # timeout, error del proveedor) JAMÁS se presenta como «no hay actividad»:
        # el cliente no debe volver a pagar por un error de verificación.
        "error_pasarela": "⚠️ No pudimos verificar tu pago en este momento. "
                          "Si ya realizaste la transferencia, no vuelvas a pagar. "
                          "Intenta verificar nuevamente más tarde.",
        # Compatibilidad con el código anterior a v1.6.6
        "error_verificacion": "⚠️ No pudimos verificar tu pago en este momento. "
                              "Si ya realizaste la transferencia, no vuelvas a pagar. "
                              "Intenta verificar nuevamente más tarde.",
    }.get(outcome, f"Estado actual: {esc(order.status)}")
    # v1.5.0: nombre comercial + «Pagar ahora» si sigue esperando pago con
    # página alojada; cancelación solo si aún se puede cancelar.
    product_row = await bundle.catalog.get(order.product_id)
    name = (product_row.name or product_row.provider_product_id) if product_row else order.provider_product_id
    pay_url = None
    if order.status == "awaiting_payment":
        from sqlalchemy import select

        from app.db.models import Payment

        res = await bundle.session.execute(
            select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc())
        )
        payment = res.scalars().first()
        pay_url = payment.invoice_url if payment else None
    # v1.7.0 (BUG-G): pedido COMPLETADO → acceso directo a la entrega
    # («🔑 Generar líneas» / «📦 Mis proxies») sin dar la vuelta al menú.
    if order.status == "completed":
        result = bundle.secret_box.unseal(order.result)
        has_plan = bool(result and result.get("kind") == "plan" and result.get("plan_id"))
        markup = delivery_keyboard(order.id, has_plan)
    else:
        markup = order_status_keyboard(
            order.id, pay_url=pay_url, can_cancel=(order.status == "awaiting_payment")
        )
    await safe_edit(
        call.message,
        f"{fmt_order(order, product_name=name)}\n\n{status_note}",
        markup,
    )


@router.callback_query(PayCB.filter(F.action == "cancel"))
async def cancel_order(call: CallbackQuery, callback_data: PayCB, bundle, user):
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is None:
        await call.answer("El pedido no se encontró o ya no es tuyo.", show_alert=True)
        return
    ok = await bundle.orders.cancel_pending(order, "Cancelado por el usuario.", actor="client")
    await call.answer("Pedido cancelado." if ok else "El pedido ya no puede cancelarse en este estado.",
                      show_alert=True)
    product_row = await bundle.catalog.get(order.product_id)
    name = (product_row.name or product_row.provider_product_id) if product_row else order.provider_product_id
    if ok:
        await safe_edit(
            call.message,
            f"{fmt_order(order, product_name=name)}\n\n✕ Pedido cancelado. No se ha cobrado nada.",
            reply_markup=order_cancelled_keyboard(),
        )
    else:
        await safe_edit(
            call.message,
            f"{fmt_order(order, product_name=name)}\n\nNo se canceló: el estado actual no lo permite.",
            reply_markup=back_home(),
        )


@router.callback_query(PayCB.filter(F.action == "change_plan"))
async def change_plan(call: CallbackQuery, callback_data: PayCB, bundle, user, state: FSMContext):
    """v1.5.0: «🔁 Cambiar plan» de la factura (estilo BotUlp).

    Cancela el pedido pendiente (sin cobro) y vuelve a la selección de
    productos para elegir otro plan. Si el pedido ya no se puede cancelar
    (p. ej. ya pagado), se vuelve igualmente al catálogo: la factura
    anterior sigue en su mensaje por si el cliente ya pagó.
    """
    order = await bundle.orders.get_for_user(user.id, callback_data.order_id)
    if order is not None and order.status == "awaiting_payment":
        await bundle.orders.cancel_pending(order, "Cambio de plan del cliente.", actor="client")
    await call.answer("Elige otro plan:")
    await _render_categories(call, bundle, user, state)


@router.callback_query(F.data == "noop")
async def noop(call: CallbackQuery):
    await call.answer()
