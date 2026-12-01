"""Fábricas de callback data y teclados inline. Sistema de diseño HacheProxy v1.5.

Reglas de navegación (v1.5.0 — rediseño de la experiencia):
- Menú del cliente: SOLO 4 acciones (Comprar proxies, Mis proxies, Mis
  pedidos, Soporte). El panel de administración es exclusivo de admins.
- Máximo 2 botones por fila; las acciones primarias ocupan una fila propia.
- Retorno consistente: "‹ Volver" (un nivel arriba) y "« Volver al menú".
- Cancelación explícita ("✕ Cancelar") en cada flujo con pasos.
- Ninguna pantalla se queda sin salida al menú.
- Ninguna etiqueta de botón contiene marcado HTML (Telegram no lo renderiza
  ahí: se mostraría el texto literal — corregido en v1.1, BUG-105).
- Todo callback_data mide menos de 64 bytes (límite de Telegram).
"""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.catalog import CATEGORY_LABELS


class MenuCB(CallbackData, prefix="menu"):
    # v1.5.0: guide/account/payments/new_ticket desaparecen (menú minimal);
    # terms sigue accesible desde la cotización y el soporte.
    action: str  # home|buy|products|history|support|terms|cancel_flow


class CatCB(CallbackData, prefix="cat"):
    action: str          # list
    category: str = ""


class ProdCB(CallbackData, prefix="prod"):
    action: str          # card|cancel
    product_id: int = 0


class QtyCB(CallbackData, prefix="qty"):
    action: str          # edit|inc|dec|min|max|next
    product_id: int
    value: int = 0


class ConfCB(CallbackData, prefix="conf"):
    action: str          # accept|cancel
    product_id: int


class OptCB(CallbackData, prefix="opt"):
    action: str          # country|period|currency
    product_id: int = 0
    arg: str = ""


class PayCB(CallbackData, prefix="pay"):
    action: str          # check|cancel|change_plan
    order_id: int


class DelivCB(CallbackData, prefix="deliv"):
    action: str          # gen_country|gen_count|gen_sticky|show
    order_id: int
    arg: str = ""


class AdminCB(CallbackData, prefix="adm"):
    section: str         # dash|catalog|pricing|clients|incidents|maintenance|export|audit|exit
    action: str = ""     # acción concreta dentro de la sección
    arg: str = ""


GEN_COUNTRIES = ["US", "DE", "GB", "FR", "ES", "BR", "NL", "CA"]
PERIODS = [30, 60, 90, 180, 365]

# Límite documentado de Telegram para callback_data (bytes).
CALLBACK_DATA_LIMIT = 64


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def home_btn() -> InlineKeyboardButton:
    """v1.5.0: etiqueta única de retorno al menú (« Volver al menú)."""
    return btn("« Volver al menú", MenuCB(action="home").pack())


def back_home() -> InlineKeyboardMarkup:
    """Retorno directo al menú principal (una sola acción, una sola fila)."""
    return kb([[home_btn()]])


def cancel_flow() -> InlineKeyboardMarkup:
    """Cancelación explícita de un flujo con pasos (limpia el estado FSM)."""
    return kb([[btn("✕ Cancelar", MenuCB(action="cancel_flow").pack())]])


def flow_cancel() -> InlineKeyboardMarkup:
    """Cancelación de un flujo con pasos + salida al menú (v1.5.0, genérica)."""
    return kb([
        [btn("✕ Cancelar", MenuCB(action="cancel_flow").pack())],
        [home_btn()],
    ])


def main_menu(is_admin: bool = False) -> InlineKeyboardMarkup:
    """v1.5.0: menú del cliente minimal — solo lo que un cliente necesita."""
    rows = [
        [btn("🛒 Comprar proxies", MenuCB(action="buy").pack()),
         btn("📦 Mis proxies", MenuCB(action="products").pack())],
        [btn("📋 Mis pedidos", MenuCB(action="history").pack()),
         btn("📞 Soporte", MenuCB(action="support").pack())],
    ]
    if is_admin:
        rows.append([btn("🛠 Panel de administración", AdminCB(section="dash").pack())])
    return kb(rows)


def support_keyboard(support_username: str = "") -> InlineKeyboardMarkup:
    """v1.5.0: soporte directo por Telegram — sin flujo de tickets.

    - Contacto oficial (botón URL a t.me/<SUPPORT_USERNAME>).
    - Canal de reportes de abuso y reclamaciones (mismo contacto oficial).
    - Condiciones de uso (reclamaciones y denuncias se rigen por ellas).
    Sin contacto configurado: solo condiciones y retorno (mensaje honesto).
    """
    from app.bot import texts

    rows: list[list[InlineKeyboardButton]] = []
    if support_username:
        rows.append([InlineKeyboardButton(
            text=texts.SUPPORT_CONTACT_LABEL, url=f"https://t.me/{support_username}"
        )])
        rows.append([InlineKeyboardButton(
            text=texts.SUPPORT_ABUSE_LABEL, url=f"https://t.me/{support_username}"
        )])
    rows.append([btn(texts.TERMS_LABEL, MenuCB(action="terms").pack())])
    rows.append([home_btn()])
    return kb(rows)


def categories_keyboard(categories: list[str]) -> InlineKeyboardMarkup:
    rows = [[btn(f"{CATEGORY_LABELS.get(cat, cat)}", CatCB(action="list", category=cat).pack())]
            for cat in categories]
    rows.append([home_btn()])
    return kb(rows)


def products_keyboard(products: list, category: str) -> InlineKeyboardMarkup:
    rows = [[btn(p.name or p.provider_product_id, ProdCB(action="card", product_id=p.id).pack())]
            for p in products]
    rows.append([btn("‹ Categorías", MenuCB(action="buy").pack()), home_btn()])
    return kb(rows)


def product_card_keyboard(p, has_options: bool) -> InlineKeyboardMarkup:
    if has_options:
        action = [btn("🌍 Elegir país y periodo", OptCB(action="country", product_id=p.id).pack())]
    else:
        action = [btn("🔢 Elegir cantidad", QtyCB(action="edit", product_id=p.id, value=p.min_quantity).pack())]
    return kb([
        action,
        [btn("‹ Categorías", MenuCB(action="buy").pack()), home_btn()],
    ])


def country_keyboard(product_id: int, countries: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    chunk: list[InlineKeyboardButton] = []
    for c in countries:
        chunk.append(btn(c, OptCB(action="country", product_id=product_id, arg=c).pack()))
        if len(chunk) == 3:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("✕ Cancelar compra", MenuCB(action="cancel_flow").pack()), home_btn()])
    return kb(rows)


def period_keyboard(product_id: int, country: str, periods: list[int]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    chunk: list[InlineKeyboardButton] = []
    for d in periods:
        # v1.1 (BUG-126): el separador de CallbackData es ':' y aiogram lo
        # prohíbe dentro de los valores — en 1.0.x este teclado empaquetaba
        # "PAIS:DIAS" y fallaba con ValueError al construir la pantalla (todo
        # el flujo per-IP estaba roto). Se codifica con '.' como separador
        # interno (los países son alpha-3 sin puntos).
        chunk.append(btn(f"{d} días", OptCB(action="period", product_id=product_id, arg=f"{country}.{d}").pack()))
        if len(chunk) == 3:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("‹ Otro país", OptCB(action="country", product_id=product_id).pack()),
                 btn("✕ Cancelar compra", MenuCB(action="cancel_flow").pack())])
    # v1.5.0: salida al menú también desde aquí (antes esta pantalla era el
    # único punto del flujo sin retorno directo al menú).
    rows.append([home_btn()])
    return kb(rows)


def currency_keyboard(
    product_id: int, currencies: list[str], allow_auto: bool = True
) -> InlineKeyboardMarkup:
    """Selección de criptomoneda de pago.

    v1.2.0: `allow_auto=False` oculta «Elegir moneda al pagar». Sin
    PUBLIC_BASE_URL no hay IPN y el pago se hace a una dirección directa,
    que exige moneda explícita.
    """
    rows: list[list[InlineKeyboardButton]] = []
    chunk: list[InlineKeyboardButton] = []
    for c in currencies:
        # v1.4.0 (BUG-05): el botón muestra MONEDA y RED (usdtbsc → USDT (BSC
        # (BEP20))); el identificador que viaja a la API es el oficial exacto.
        from app.money import currency_label
        chunk.append(btn(currency_label(c), OptCB(action="currency", product_id=product_id, arg=c).pack()))
        if len(chunk) == 3:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    if allow_auto:
        rows.append([btn("💱 Elegir moneda al pagar", OptCB(action="currency", product_id=product_id, arg="auto").pack())])
    rows.append([btn("✕ Cancelar compra", MenuCB(action="cancel_flow").pack()), home_btn()])
    return kb(rows)


def quantity_keyboard(product_id: int, value: int, min_q: int, max_q: int | None, unit: str) -> InlineKeyboardMarkup:
    dec = max(min_q, value - 1)
    new_max = max_q if max_q is not None else value + 100
    inc = min(new_max, value + 1)
    limits = [btn(f"Mínimo {min_q}", QtyCB(action="min", product_id=product_id, value=min_q).pack())]
    if max_q is not None:
        limits.append(btn(f"Máximo {max_q}", QtyCB(action="max", product_id=product_id, value=max_q).pack()))
    rows = [
        [
            btn("−", QtyCB(action="dec", product_id=product_id, value=dec).pack()),
            btn(f"{value} {unit}", "noop"),
            btn("+", QtyCB(action="inc", product_id=product_id, value=inc).pack()),
        ],
        limits,
        [btn("✓ Cotizar y continuar", QtyCB(action="next", product_id=product_id, value=value).pack())],
        [btn("✕ Cancelar compra", MenuCB(action="cancel_flow").pack()), home_btn()],
    ]
    return kb(rows)


def confirm_keyboard(product_id: int) -> InlineKeyboardMarkup:
    """v1.5.0: las condiciones completas se consultan AQUÍ (al aceptar), no
    como botón suelto del menú principal. «Ver condiciones» abre la pantalla
    de condiciones SIN limpiar el FSM: la cotización sigue en el mensaje
    anterior y «Acepto» sigue siendo válido al volver."""
    return kb([
        [btn("✓ Acepto y continúo", ConfCB(action="accept", product_id=product_id).pack())],
        [btn("📜 Ver condiciones", MenuCB(action="terms").pack())],
        [btn("✕ Cancelar compra", ConfCB(action="cancel", product_id=product_id).pack())],
    ])


def invoice_keyboard(order_id: int, pay_url: str | None = None) -> InlineKeyboardMarkup:
    """v1.5.0: factura estilo BotUlp (interfaz de facturas alojadas).

    - 💳 Pagar ahora (URL de la factura alojada; en pago directo no hay
      página: los datos de pago van en el propio mensaje).
    - 🔄 Ya pagué (verificación contra NOWPayments) | 🔁 Cambiar plan.
    - ❌ Cancelar pago · 📞 Soporte · « Volver al menú.
    """
    rows: list[list[InlineKeyboardButton]] = []
    if pay_url:
        rows.append([InlineKeyboardButton(text="💳 Pagar ahora", url=pay_url)])
    rows.append([
        btn("🔄 Ya pagué", PayCB(action="check", order_id=order_id).pack()),
        btn("🔁 Cambiar plan", PayCB(action="change_plan", order_id=order_id).pack()),
    ])
    rows.append([btn("❌ Cancelar pago", PayCB(action="cancel", order_id=order_id).pack())])
    rows.append([btn("📞 Soporte", MenuCB(action="support").pack())])
    rows.append([home_btn()])
    return kb(rows)


def order_status_keyboard(
    order_id: int, pay_url: str | None = None, can_cancel: bool = False
) -> InlineKeyboardMarkup:
    """v1.5.0: pantalla de estado con la misma distribución que la factura.
    «Pagar ahora» solo si aún espera pago con página alojada; «Cancelar pago»
    solo si aún se puede cancelar (esperando pago)."""
    rows: list[list[InlineKeyboardButton]] = []
    if pay_url:
        rows.append([InlineKeyboardButton(text="💳 Pagar ahora", url=pay_url)])
    rows.append([btn("🔄 Actualizar estado", PayCB(action="check", order_id=order_id).pack())])
    if can_cancel:
        rows.append([btn("❌ Cancelar pago", PayCB(action="cancel", order_id=order_id).pack())])
    rows.append([home_btn()])
    return kb(rows)


def order_cancelled_keyboard() -> InlineKeyboardMarkup:
    return kb([[btn("🛒 Comprar proxies", MenuCB(action="buy").pack())], [home_btn()]])


def history_keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    """Teclado de «Mis pedidos»: filas generadas + salida fija."""
    rows.append([home_btn()])
    return kb(rows)


def products_list_keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    rows.append([home_btn()])
    return kb(rows)


def generate_country_keyboard(order_id: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    chunk: list[InlineKeyboardButton] = []
    for c in GEN_COUNTRIES:
        chunk.append(btn(c, DelivCB(action="gen_country", order_id=order_id, arg=c).pack()))
        if len(chunk) == 4:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("📦 Mis proxies", MenuCB(action="products").pack()), home_btn()])
    return kb(rows)


def delivery_keyboard(order_id: int, has_plan: bool) -> InlineKeyboardMarkup:
    rows = []
    if has_plan:
        rows.append([btn("🔑 Generar líneas de proxy", DelivCB(action="gen_country", order_id=order_id).pack())])
    rows.append([btn("📦 Mis proxies", MenuCB(action="products").pack()), home_btn()])
    return kb(rows)
