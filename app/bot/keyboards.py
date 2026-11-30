"""Fábricas de callback data y teclados inline."""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.catalog import CATEGORY_LABELS


class MenuCB(CallbackData, prefix="menu"):
    action: str  # home|buy|products|payments|history|guide|account|support|terms


class CatCB(CallbackData, prefix="cat"):
    action: str          # list
    category: str = ""


class ProdCB(CallbackData, prefix="prod"):
    action: str          # card|cancel
    product_id: int = 0


class QtyCB(CallbackData, prefix="qty"):
    action: str          # inc|dec|min|max|next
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
    action: str          # check|cancel|refresh
    order_id: int


class DelivCB(CallbackData, prefix="deliv"):
    action: str          # gen_country|gen_count|gen_sticky|show
    order_id: int
    arg: str = ""


class AdminCB(CallbackData, prefix="adm"):
    section: str         # dash|catalog|pricing|clients|incidents|maintenance|export|audit
    action: str = ""     # sección concreta
    arg: str = ""


GEN_COUNTRIES = ["US", "DE", "GB", "FR", "ES", "BR", "NL", "CA"]
PERIODS = [30, 60, 90, 180, 365]


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def main_menu(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [btn("🛒 Comprar proxies", MenuCB(action="buy").pack()),
         btn("📦 Mis productos", MenuCB(action="products").pack())],
        [btn("💳 Pagos y facturas", MenuCB(action="payments").pack()),
         btn("📋 Historial de pedidos", MenuCB(action="history").pack())],
        [btn("📖 Guía de uso", MenuCB(action="guide").pack()),
         btn("👤 Mi cuenta", MenuCB(action="account").pack())],
        [btn("🛟 Soporte", MenuCB(action="support").pack()),
         btn("📜 Términos y condiciones", MenuCB(action="terms").pack())],
    ]
    if is_admin:
        rows.append([btn("🛠️ Panel de administración", AdminCB(section="dash").pack())])
    return kb(rows)


def back_home() -> InlineKeyboardMarkup:
    return kb([[btn("⬅️ Menú principal", MenuCB(action="home").pack())]])


def categories_keyboard(categories: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for cat in categories:
        rows.append([btn(f"📂 {CATEGORY_LABELS.get(cat, cat)}", CatCB(action="list", category=cat).pack())])
    rows.append([btn("⬅️ Menú principal", MenuCB(action="home").pack())])
    return kb(rows)


def products_keyboard(products: list, category: str) -> InlineKeyboardMarkup:
    rows = []
    for p in products:
        rows.append([btn(f"🔹 {p.name or p.provider_product_id}", ProdCB(action="card", product_id=p.id).pack())])
    rows.append(
        [btn("⬅️ Categorías", MenuCB(action="buy").pack()),
         btn("🏠 Menú", MenuCB(action="home").pack())]
    )
    return kb(rows)


def product_card_keyboard(p, has_options: bool) -> InlineKeyboardMarkup:
    rows = []
    if has_options:
        rows.append([btn("🌍 Elegir país y periodo", OptCB(action="country", product_id=p.id).pack())])
    else:
        rows.append([btn("🔢 Elegir cantidad", QtyCB(action="next", product_id=p.id, value=p.min_quantity).pack())])
    rows.append(
        [btn("⬅️ Productos", CatCB(action="list", category=p.category).pack()),
         btn("🏠 Menú", MenuCB(action="home").pack())]
    )
    return kb(rows)


def country_keyboard(product_id: int, countries: list[str]) -> InlineKeyboardMarkup:
    rows = []
    chunk: list[InlineKeyboardButton] = []
    for c in countries:
        chunk.append(btn(c, OptCB(action="country", product_id=product_id, arg=c).pack()))
        if len(chunk) == 3:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("⬅️ Categorías", MenuCB(action="buy").pack())])
    return kb(rows)


def period_keyboard(product_id: int, country: str, periods: list[int]) -> InlineKeyboardMarkup:
    rows = []
    chunk: list[InlineKeyboardButton] = []
    for d in periods:
        chunk.append(btn(f"{d} días", OptCB(action="period", product_id=product_id, arg=f"{country}:{d}").pack()))
        if len(chunk) == 3:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("⬅️ Volver", OptCB(action="country", product_id=product_id).pack())])
    return kb(rows)


def currency_keyboard(product_id: int, currencies: list[str]) -> InlineKeyboardMarkup:
    rows = []
    chunk: list[InlineKeyboardButton] = []
    for c in currencies:
        chunk.append(btn(c.upper(), OptCB(action="currency", product_id=product_id, arg=c).pack()))
        if len(chunk) == 3:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("💱 Elegir en el pago (recomendado)", OptCB(action="currency", product_id=product_id, arg="auto").pack())])
    return kb(rows)


def quantity_keyboard(product_id: int, value: int, min_q: int, max_q: int | None, unit: str) -> InlineKeyboardMarkup:
    dec = max(min_q, value - 1)
    new_max = max_q if max_q is not None else value + 100
    inc = min(new_max, value + 1)
    rows = [
        [
            btn("➖", QtyCB(action="dec", product_id=product_id, value=dec).pack()),
            btn(f"<b>{value} {unit}</b>", "noop"),
            btn("➕", QtyCB(action="inc", product_id=product_id, value=inc).pack()),
        ],
        [
            btn(f"Mín {min_q}", QtyCB(action="min", product_id=product_id, value=min_q).pack()),
        ]
        + (
            [btn(f"Máx {max_q}", QtyCB(action="max", product_id=product_id, value=max_q).pack())]
            if max_q is not None else []
        ),
        [btn("✅ Cotizar", QtyCB(action="next", product_id=product_id, value=value).pack())],
        [btn("⬅️ Productos", MenuCB(action="buy").pack()), btn("🏠 Menú", MenuCB(action="home").pack())],
    ]
    return kb(rows)


def confirm_keyboard(product_id: int) -> InlineKeyboardMarkup:
    return kb([
        [btn("✅ Acepto los términos y continuar", ConfCB(action="accept", product_id=product_id).pack())],
        [btn("❌ Cancelar", ConfCB(action="cancel", product_id=product_id).pack())],
    ])


def invoice_keyboard(order_id: int, pay_url: str | None = None) -> InlineKeyboardMarkup:
    first = []
    if pay_url:
        first.append(InlineKeyboardButton(text="🔗 Abrir página de pago", url=pay_url))
    first.append(btn("🔄 Verificar pago", PayCB(action="check", order_id=order_id).pack()))
    return kb([
        first,
        [btn("❌ Cancelar pedido", PayCB(action="cancel", order_id=order_id).pack())],
        [btn("🏠 Menú", MenuCB(action="home").pack())],
    ])


def order_status_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return kb([
        [btn("🔄 Actualizar estado", PayCB(action="check", order_id=order_id).pack())],
        [btn("🏠 Menú", MenuCB(action="home").pack())],
    ])


def generate_country_keyboard(order_id: int) -> InlineKeyboardMarkup:
    rows = []
    chunk: list[InlineKeyboardButton] = []
    for c in GEN_COUNTRIES:
        chunk.append(btn(c, DelivCB(action="gen_country", order_id=order_id, arg=c).pack()))
        if len(chunk) == 4:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("📦 Mis productos", MenuCB(action="products").pack())])
    return kb(rows)


def noop() -> InlineKeyboardMarkup:
    return kb([[btn("…", "noop")]])
