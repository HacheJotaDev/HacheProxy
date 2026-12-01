"""Fábricas de callback data y teclados inline. Sistema de diseño HacheProxy v1.6.

Reglas de navegación (v1.6.2 — rediseño limpio):
- Menú del cliente: 3 acciones (Comprar proxies, Mis proxies, Mis pedidos)
  más «✉️ Contacto» SOLO si hay contacto configurado (botón URL directo,
  sin pantalla de soporte). El panel de administración es exclusivo de admins.
- Máximo 2 botones por fila; las acciones primarias ocupan una fila propia.
  Excepción: rejillas (países 4/fila, presets de cantidad 3/fila, conteo de
  líneas 6/fila).
- Retorno consistente: "‹ Volver" (un nivel arriba) y "« Volver al menú".
- Cancelación explícita ("✕ Cancelar") en cada flujo con pasos.
- Ninguna pantalla se queda sin salida al menú.
- Ninguna etiqueta de botón contiene marcado HTML (Telegram no lo renderiza
  ahí: se mostraría el texto literal — corregido en v1.1, BUG-105).
- Todo callback_data mide menos de 64 bytes (límite de Telegram).
- v1.6.11: el flujo del cliente es 100% por botones — paquetes de cantidad
  predefinidos y entrega de líneas stateless (modo · país · sesión · cantidad
  viajan en callback_data, sin FSM).
- v1.8.2: TODOS los botones llevan su EMOJI PREMIUM (Bot API 9.4
  `icon_custom_emoji_id`): `btn()` convierte el emoji inicial de la etiqueta
  en icono vía app/bot/icons.py, con degradación automática a emoji Unicode
  en la etiqueta si la API lo rechaza (propietario sin Premium).
"""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.icons import boton_premium
from app.services.catalog import CATEGORY_LABELS


class MenuCB(CallbackData, prefix="menu"):
    # v1.6.2: support/terms desaparecen (sin pantalla de soporte ni
    # condiciones); los callback antiguos simplemente no tienen handler.
    # v1.7.0: `arg` añade paginación a «Mis pedidos» (número de página).
    action: str  # home|buy|products|history|cancel_flow
    arg: str = ""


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
    action: str          # country|period (v1.6.0: currency fuera del bot)
    product_id: int = 0
    arg: str = ""


class PayCB(CallbackData, prefix="pay"):
    action: str          # check|cancel|change_plan
    order_id: int


class DelivCB(CallbackData, prefix="deliv"):
    """v1.6.11: flujo de entrega 100% stateless por callbacks.

    arg codifica el contexto acumulado con '.' como separador interno
    (aiogram prohibe ':' dentro de los valores):
    - entry:        ""                          → pantalla «Rotativa / Por país»
    - mode:         "rot" | "country"           → tipo de líneas
    - country:      "country.US"                → país elegido (solo modo country)
    - sticky:       "{mode}.{país}.{rot|fix}"   → comportamiento de la IP
    - count:        "{mode}.{país}.{sticky}.{N}" → GENERA las líneas
    - show:         ""                          → pantalla de entrega del pedido
    El país vacío (rotación global) deja segmento vacío: "rot..rot".
    """
    action: str          # entry|mode|country|sticky|count|show
    order_id: int
    arg: str = ""


class AdminCB(CallbackData, prefix="adm"):
    section: str         # dash|catalog|pricing|clients|incidents|system|update|exit
    action: str = ""     # acción concreta dentro de la sección
    arg: str = ""        # v1.7.0: contexto "id.token" (ajustes por botones)


# v1.6.11: rejilla ampliada a 16 países habituales (4 por fila); la
# rotación global no necesita país. Códigos alpha-2 del gateway.
GEN_COUNTRIES = [
    "US", "DE", "GB", "FR",
    "ES", "BR", "NL", "CA",
    "MX", "AR", "CO", "IT",
    "PL", "TR", "IN", "JP",
]
PERIODS = [30, 60, 90, 180, 365]

# v1.6.11: paquetes predefinidos por unidad (todo por botones, sin teclear).
# Docs oficiales: «A menu of packages (1 GB, 5 GB, 10 GB) is one product id
# ordered with different quantity values».
GB_PRESETS = [1, 5, 10, 25, 50, 100]
IP_PRESETS = [1, 2, 5, 10, 25]
GEN_COUNT_PRESETS = [1, 2, 3, 5, 10, 20]


def quantity_presets(unit: str, min_q: int, max_q: int | None) -> list[int]:
    """Paquetes predefinidos de la unidad, acotados al rango del producto."""
    base = GB_PRESETS if (unit or "").upper().startswith("GB") else IP_PRESETS
    out = [q for q in base if min_q <= q <= (max_q or q)]
    if min_q not in out:
        out = sorted(out + [min_q])
    return out or [min_q]

# Límite documentado de Telegram para callback_data (bytes).
CALLBACK_DATA_LIMIT = 64


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def btn(text: str, data: str) -> InlineKeyboardButton:
    """Botón de acción (v1.8.2): si la etiqueta empieza con un emoji del
    catálogo premium, el emoji viaja como ICONO del botón
    (`icon_custom_emoji_id`, Bot API 9.4) y la etiqueta queda limpia — nunca
    emoji doble. Degradación automática en app/bot/icons.py."""
    return boton_premium(text, callback_data=data)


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


def main_menu(is_admin: bool = False, support_username: str = "") -> InlineKeyboardMarkup:
    """v1.6.2: menú del cliente limpio — 3 acciones + «✉️ Contacto» directo
    (botón URL a t.me) SOLO si hay contacto configurado. Sin pantalla de
    soporte: menos pantallas, menos ruido."""
    rows = [
        [btn("🛒 Comprar proxies", MenuCB(action="buy").pack()),
         btn("📦 Mis proxies", MenuCB(action="products").pack())],
        [btn("📋 Mis pedidos", MenuCB(action="history").pack())],
    ]
    if support_username:
        from app.bot import texts

        rows[-1].append(boton_premium(
            texts.CONTACT_LABEL, url=f"https://t.me/{support_username}"
        ))
    if is_admin:
        rows.append([btn("🛠 Panel de administración", AdminCB(section="dash").pack())])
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

def currency_keyboard(*args, **kwargs):  # pragma: no cover — eliminada en v1.6.0
    """ELIMINADA (v1.6.0): la criptomoneda se elige en la página de la
    factura alojada de NOWPayments, no dentro de Telegram."""
    raise NotImplementedError(
        "v1.6.0: sin selector interno de criptomonedas — la moneda se elige "
        "en la página de NOWPayments (POST /v1/invoice sin pay_currency)."
    )


def quantity_keyboard(product_id: int, value: int, min_q: int, max_q: int | None, unit: str) -> InlineKeyboardMarkup:
    """v1.6.11: selección de cantidad 100% por botones — paquetes
    predefinidos + pasos finos −/+. Nada de teclear."""
    dec = max(min_q, value - 1)
    new_max = max_q if max_q is not None else value + 100
    inc = min(new_max, value + 1)
    # Paquetes predefinidos (máx. 6, en filas de 3), marcando el elegido.
    presets = quantity_presets(unit, min_q, max_q)[:6]
    preset_rows: list[list[InlineKeyboardButton]] = []
    chunk: list[InlineKeyboardButton] = []
    for q in presets:
        label = f"✓ {q} {unit}" if q == value else f"{q} {unit}"
        chunk.append(btn(label, QtyCB(action="preset", product_id=product_id, value=q).pack()))
        if len(chunk) == 3:
            preset_rows.append(chunk)
            chunk = []
    if chunk:
        preset_rows.append(chunk)
    limits = [btn(f"Mínimo {min_q}", QtyCB(action="min", product_id=product_id, value=min_q).pack())]
    if max_q is not None:
        limits.append(btn(f"Máximo {max_q}", QtyCB(action="max", product_id=product_id, value=max_q).pack()))
    rows = [
        [
            btn("−", QtyCB(action="dec", product_id=product_id, value=dec).pack()),
            btn(f"{value} {unit}", "noop"),
            btn("+", QtyCB(action="inc", product_id=product_id, value=inc).pack()),
        ],
        *preset_rows,
        limits,
        [btn("✓ Cotizar y continuar", QtyCB(action="next", product_id=product_id, value=value).pack())],
        [btn("✕ Cancelar compra", MenuCB(action="cancel_flow").pack()), home_btn()],
    ]
    return kb(rows)


def confirm_keyboard(product_id: int) -> InlineKeyboardMarkup:
    """v1.6.2: confirmación limpia — Confirmar pedido o cancelar. La pantalla
    de condiciones desaparece de la interfaz (el pedido conserva su sello
    interno de versión como registro de auditoría)."""
    return kb([
        [btn("✓ Confirmar pedido", ConfCB(action="accept", product_id=product_id).pack())],
        [btn("✕ Cancelar compra", ConfCB(action="cancel", product_id=product_id).pack())],
    ])


def invoice_keyboard(order_id: int, pay_url: str | None = None) -> InlineKeyboardMarkup:
    """Factura estilo BotUlp (interfaz de facturas alojadas).

    v1.6.0: la factura alojada es el ÚNICO formato de pago, así que
    «💳 Pagar ahora» (enlace individual de NOWPayments) está SIEMPRE.
    - 🔄 Ya pagué (verificación contra NOWPayments) | 🔁 Cambiar plan.
    - ❌ Cancelar pago · « Volver al menú (v1.6.2: sin botón de soporte).
    """
    rows: list[list[InlineKeyboardButton]] = []
    if pay_url:
        rows.append([boton_premium("💳 Pagar ahora", url=pay_url)])
    rows.append([
        btn("🔄 Ya pagué", PayCB(action="check", order_id=order_id).pack()),
        btn("🔁 Cambiar plan", PayCB(action="change_plan", order_id=order_id).pack()),
    ])
    rows.append([btn("❌ Cancelar pago", PayCB(action="cancel", order_id=order_id).pack())])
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
        rows.append([boton_premium("💳 Pagar ahora", url=pay_url)])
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


# ------------------------------------------------------------- entrega (v1.6.11)
# Flujo 100% por botones y STATELESS: todo el contexto viaja en callback_data
# (sin FSM que caduque). Contrato oficial de generación:
# - Rotativa global  → cuerpo sin `country` (rotación mundial)
# - Por país         → `country` en el cuerpo
# - IP cambiante     → sin `stickyMinutes` (la IP cambia en cada petición)
# - IP fija (sticky) → `stickyMinutes` presente


def _deliv_ctx(mode: str, country: str = "", sticky: str = "", count: int = 0) -> str:
    """Contexto posicional "modo.país.sesion[.cantidad]" con '.' interno."""
    parts = [mode, country, sticky]
    if count:
        parts.append(str(count))
    return ".".join(parts)


def delivery_keyboard(order_id: int, has_plan: bool) -> InlineKeyboardMarkup:
    rows = []
    if has_plan:
        rows.append([btn("🔑 Generar líneas de proxy", DelivCB(action="entry", order_id=order_id).pack())])
    rows.append([btn("📦 Mis proxies", MenuCB(action="products").pack()), home_btn()])
    return kb(rows)


def delivery_entry_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """Paso 1 · Tipo de líneas: rotación global o país concreto."""
    return kb([
        [btn("🔄 Rotativa — IP variable", DelivCB(action="mode", order_id=order_id, arg="rot").pack())],
        [btn("🌍 Por país — tú eliges", DelivCB(action="mode", order_id=order_id, arg="country").pack())],
        [btn("‹ Volver", DelivCB(action="show", order_id=order_id).pack()), home_btn()],
    ])


def generate_country_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """Paso 2 (modo país): rejilla de países; cada botón lleva el modo fijo."""
    rows: list[list[InlineKeyboardButton]] = []
    chunk: list[InlineKeyboardButton] = []
    for c in GEN_COUNTRIES:
        chunk.append(btn(
            _country_flag(c) + c,
            DelivCB(action="country", order_id=order_id, arg=f"country.{c}").pack(),
        ))
        if len(chunk) == 4:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("‹ Tipo de líneas", DelivCB(action="entry", order_id=order_id).pack()), home_btn()])
    return kb(rows)


def delivery_sticky_keyboard(order_id: int, mode: str, country: str = "") -> InlineKeyboardMarkup:
    """Paso 2/3 · Comportamiento de la IP: cambiante (rotativa) o fija (sticky)."""
    back = DelivCB(action="entry", order_id=order_id)
    if mode == "country" and country:
        back = DelivCB(action="mode", order_id=order_id, arg="country")
    # El contexto SIEMPRE lleva las 3 posiciones (modo.país.sesión); la sesión
    # se pasa explícita para que el país vacío no desplace el parseo.
    return kb([
        [btn("🔄 IP cambiante (rota sola)", DelivCB(action="sticky", order_id=order_id, arg=_deliv_ctx(mode, country, "rot")).pack())],
        [btn("📌 IP fija (misma IP)", DelivCB(action="sticky", order_id=order_id, arg=_deliv_ctx(mode, country, "fix")).pack())],
        [btn("‹ Volver", back.pack()), home_btn()],
    ])


def delivery_count_keyboard(order_id: int, mode: str, country: str = "", sticky: str = "rot") -> InlineKeyboardMarkup:
    """Paso final · cuántas líneas (presets 1–20; la generación es gratis y
    repetible: el tráfico se cobra solo al usarlas)."""
    ctx = _deliv_ctx(mode, country, sticky)
    rows: list[list[InlineKeyboardButton]] = []
    chunk: list[InlineKeyboardButton] = []
    for n in GEN_COUNT_PRESETS:
        chunk.append(btn(f"{n}", DelivCB(action="count", order_id=order_id, arg=f"{ctx}.{n}").pack()))
        if len(chunk) == 6:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([btn("‹ Volver", DelivCB(action="sticky", order_id=order_id, arg=ctx).pack()), home_btn()])
    return kb(rows)


def _country_flag(code: str) -> str:
    """Emoji de bandera para un código alpha-2 (sin dependencias externas)."""
    try:
        return "".join(chr(ord(c) + 127397) for c in code.upper()) + " "
    except Exception:  # noqa: BLE001 — decorativo: sin bandera si algo falla
        return ""


# ══════════════════════════════════════════════════════════════════════════
# v1.7.0 — PANEL 100% POR BOTONES
# Nada de «envía el valor»: cada ajuste del panel se cambia con steppers y
# presets (cada toque se guarda al instante). Los tokens viajan en
# callback_data con '.' como separador interno (aiogram prohibe ':').
#   % keys   → token "p10" (+10 %), "m0.5" (−0.5 %), "v75" (fijar 75 %)
#   $ keys   → token en CÉNTIMOS: "p25" (+$0.25), "m100" (−$1.00), "v150"
# ══════════════════════════════════════════════════════════════════════════

PRICING_EDITORS: dict[str, dict] = {
    "global_markup": {
        "title": "🧮 Recargo global",
        "steps": [-10, -5, -1, 1, 5, 10],          # puntos de %
        "presets": [50, 75, 100, 125, 150, 200, 300],
        "unit": "%",
        "is_cents": False,
        "setting": "global_markup_percent",
        "min": 0, "max": 1000,
        "hint": "Sin precio directo, cada producto se vende a costo + este recargo.",
    },
    "fee_percent": {
        "title": "🧮 Comisión estimada",
        "steps": [-1, -0.5, -0.1, 0.1, 0.5, 1],
        "presets": [0.5, 1, 2, 3, 5],
        "unit": "%",
        "is_cents": False,
        "setting": "estimated_fee_percent",
        "min": 0, "max": 99.99,
        "hint": "Comisión estimada de la pasarela para calcular el precio bruto.",
    },
    "min_profit": {
        "title": "💵 Beneficio mínimo",
        "steps": [-100, -50, -25, 25, 50, 100],    # céntimos (±$1.00 … ±$0.25)
        "presets": [25, 50, 100, 200, 500],
        "unit": "$",
        "is_cents": True,
        "setting": "min_profit_cents",
        "min": 0, "max": 100_000,
        "hint": "Si una cotización deja menos que esto, se rechaza y se avisa.",
    },
    "price_floor": {
        "title": "🧱 Suelo de precio",
        "steps": [-100, -50, -25, 25, 50, 100],
        "presets": [50, 100, 150, 200],
        "unit": "$",
        "is_cents": True,
        "setting": "price_floor_cents",
        "min": 0, "max": 100_000,
        "hint": "Ningún precio de venta puede quedar por debajo de este suelo.",
    },
}

# Pasos del editor de precio DIRECTO por producto (céntimos): ±$1.00,
# ±$0.50 y ±$0.10 (v1.8.0: fuera el ±$0.05 — ruido innecesario).
PRICE_STEPS_CENTS = [-100, -50, -10, 10, 50, 100]

# Motivos de suspensión por botones (el admin ya no teclea el motivo).
SUSPEND_REASONS: dict[str, str] = {
    "spam": "Spam o publicidad no autorizada desde la red del bot",
    "abuse": "Abuso de la red (usos prohibidos por las condiciones)",
    "fraud": "Fraude de pago o contracargo",
    "resale": "Reventa no autorizada de líneas del bot",
    "other": "Incumplimiento de las condiciones de uso",
}

# Respuestas rápidas por botones a tickets de soporte. «resolved» cierra.
TICKET_REPLIES: dict[str, str] = {
    "working": "Gracias por tu paciencia: estamos trabajando en tu caso y te avisamos en cuanto esté resuelto.",
    "lines": "Intenta generar tus líneas de nuevo desde «Mis proxies»; si el problema continúa lo revisamos de inmediato.",
    "paid": "Tu pago quedó confirmado: el pedido continúa el proceso automáticamente.",
    "info": "Necesitamos un poco más de información sobre tu caso para poder ayudarte.",
    "resolved": "Tu caso quedó resuelto y el ticket se cierra. ¡Gracias por escribirnos!",
}

# Resoluciones por botones para reportes de abuso.
ABUSE_RESOLUTIONS: dict[str, str] = {
    "reviewed": "Caso revisado; se cierra el reporte.",
    "warned": "Cliente advertido; se cierra el reporte.",
    "suspended": "Cliente suspendido por abuso; reporte cerrado.",
    "false": "Falso positivo; se cierra el reporte.",
}


def _fmt_pricing_value(key: str, value) -> str:
    """Valor legible según el editor (puntos de % o céntimos de USD)."""
    cfg = PRICING_EDITORS[key]
    if cfg["is_cents"]:
        from app.money import fmt_usd

        return fmt_usd(int(value))
    value = float(value)
    return f"{value:.2f}".rstrip("0").rstrip(".") + f" {cfg['unit']}"


def _step_label(step, unit: str, is_cents: bool) -> str:
    sign = "➕" if step > 0 else "➖"
    if is_cents:
        from app.money import fmt_usd

        return f"{sign}{fmt_usd(abs(step))}"
    value = f"{abs(step):.2f}".rstrip("0").rstrip(".")
    return f"{sign}{value}{unit}"


def pricing_editor_keyboard(key: str, current) -> InlineKeyboardMarkup:
    """Editor de un ajuste del precio automático: steppers + presets.

    Cada botón guarda el nuevo valor al instante (acción «adj» con token);
    «v…» fija el valor exacto del preset. La sesión nunca pide teclear."""
    cfg = PRICING_EDITORS[key]
    rows: list[list[InlineKeyboardButton]] = []
    # Steppers: 3 por fila, ordenados de mayor a menor (negativos primero).
    steps = sorted(cfg["steps"], reverse=True)
    for i in range(0, len(steps), 3):
        chunk = []
        for step in steps[i:i + 3]:
            token = ("p" if step > 0 else "m") + str(abs(step))
            chunk.append(btn(_step_label(step, cfg["unit"], cfg["is_cents"]),
                             AdminCB(section="pricing", action="adj", arg=f"{key}.{token}").pack()))
        rows.append(chunk)
    # Presets: 3 por fila; el activo va marcado con ✓.
    for i in range(0, len(cfg["presets"]), 3):
        chunk = []
        for preset in cfg["presets"][i:i + 3]:
            active = bool(current is not None and float(preset) == float(current))
            label = ("✓ " if active else "") + _fmt_pricing_value(key, preset)
            chunk.append(btn(label, AdminCB(section="pricing", action="adj",
                                            arg=f"{key}.v{preset}").pack()))
        rows.append(chunk)
    rows.append([btn("‹ Productos y precios", AdminCB(section="catalog").pack())])
    return kb(rows)


def product_price_editor_keyboard(product, sell_cents: int | None, page: int = 0) -> InlineKeyboardMarkup:
    """Editor por botones del precio DIRECTO de venta de un producto
    (v1.8.0 simplificado): steppers ±$1.00/±$0.50/±$0.10 + presets del
    costo (×2 ×3 ×4) + «Automático» (quita el precio directo) y UNA
    salida: volver a la ficha del producto."""
    pid = product.id
    ctx = f"{pid}.{page}"          # conserva la página del catálogo
    rows: list[list[InlineKeyboardButton]] = []

    def adj(step: int) -> InlineKeyboardButton:
        sign = "p" if step > 0 else "m"
        return btn(_step_label(step, "$", True),
                   AdminCB(section="catalog", action="price_adj", arg=f"{ctx}.{sign}{abs(step)}").pack())

    rows.append([adj(-100), adj(-50), adj(-10)])
    rows.append([adj(10), adj(50), adj(100)])
    if product.cost_cents:
        chunk = []
        for mult in (2, 3, 4):
            cents = product.cost_cents * mult
            active = sell_cents == cents
            from app.money import fmt_usd

            chunk.append(btn(
                ("✓ " if active else "") + f"×{mult} = {fmt_usd(cents)}",
                AdminCB(section="catalog", action="price_adj", arg=f"{ctx}.v{cents}").pack(),
            ))
        rows.append(chunk)
    rows.append([btn("♻️ Automático (costo + recargo)",
                     AdminCB(section="catalog", action="price_adj", arg=f"{ctx}.auto").pack())])
    rows.append([btn("‹ Volver al producto",
                     AdminCB(section="catalog", action="view", arg=ctx).pack())])
    return kb(rows)


def suspend_reasons_keyboard(user_id: int) -> InlineKeyboardMarkup:
    """Motivos de suspensión por botones (sin teclear el motivo)."""
    rows = [
        [btn(f"⛔ {label[:48]}",
             AdminCB(section="clients", action="suspend_go", arg=f"{user_id}.{code}").pack())]
        for code, label in SUSPEND_REASONS.items()
    ]
    rows.append([btn("‹ Cliente", AdminCB(section="clients", action="view", arg=str(user_id)).pack()),
                 btn("‹ Clientes", AdminCB(section="clients").pack())])
    return kb(rows)


def ticket_replies_keyboard(ticket_id: int) -> InlineKeyboardMarkup:
    """Respuestas rápidas por botones para un ticket (sin teclear)."""
    rows = [
        [btn(f"💬 {label[:44]}…",
             AdminCB(section="incidents", action="reply_go", arg=f"{ticket_id}.{code}").pack())]
        for code, label in TICKET_REPLIES.items()
    ]
    rows.append([btn("⏹ Cerrar sin responder",
                     AdminCB(section="incidents", action="close", arg=str(ticket_id)).pack())])
    rows.append([btn("‹ Alertas", AdminCB(section="incidents").pack())])
    return kb(rows)


def abuse_resolution_keyboard(report_id: int) -> InlineKeyboardMarkup:
    """Resoluciones por botones para un reporte de abuso (sin teclear)."""
    rows = [
        [btn(f"✅ {label[:44]}",
             AdminCB(section="incidents", action="resolve_go", arg=f"{report_id}.{code}").pack())]
        for code, label in ABUSE_RESOLUTIONS.items()
    ]
    rows.append([btn("‹ Alertas", AdminCB(section="incidents").pack())])
    return kb(rows)


def update_keyboard(update_available: bool, remote_version: str) -> InlineKeyboardMarkup:
    """Pantalla de /updateBot: buscar, instalar (si hay novedad) y reiniciar."""
    rows = [[btn("🔄 Buscar de nuevo", AdminCB(section="update", action="check").pack())]]
    if update_available and remote_version:
        rows.append([btn(f"⬇️ Instalar v{remote_version}",
                         AdminCB(section="update", action="install").pack())])
    rows.append([btn("🛑 Reiniciar bot", AdminCB(section="update", action="restart").pack())])
    rows.append([btn("‹ Panel", AdminCB(section="dash").pack())])
    return kb(rows)


def update_confirm_keyboard(install: bool) -> InlineKeyboardMarkup:
    """Confirmación antes de instalar o reiniciar (acción destructiva)."""
    if install:
        rows = [[btn("✅ Sí, instalar ahora", AdminCB(section="update", action="go").pack())]]
    else:
        rows = [[btn("🛑 Sí, reiniciar ahora", AdminCB(section="update", action="restart_go").pack())]]
    rows.append([btn("✕ Cancelar", AdminCB(section="update", action="check").pack())])
    return kb(rows)
