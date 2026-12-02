"""Utilidades del bot: edición segura, escape HTML y render de textos de negocio.

v1.1 — formato unificado de pantallas (mismo patrón en todos los clientes de
Telegram): encabezado con estado, datos en líneas con «·», bloques separados
por línea en blanco. `fmt_invoice` añade el guard de URL vacía (un
`<a href="">` provoca TelegramBadRequest y pantalla rota, BUG-123).
"""

from __future__ import annotations

import html
from datetime import datetime, timezone

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message

from app.bot.emojis import pe
from app.bot.icons import apagar_iconos, markup_sin_iconos, parece_error_de_icono
from app.db.models import Order, Product
from app.money import currency_label, fmt_usd
from app.services.pricing import Quote

STATUS_LABELS = {
    "awaiting_payment": "⏳ Esperando pago",
    "paid": "💰 Pagado",
    "provisioning": "⚙️ Aprovisionando",
    "completed": "✅ Completado",
    "failed": "❌ Fallido",
    "cancelled": "🚫 Cancelado",
    "refunded": "↩️ Reembolsado",
    "review": "🔍 En revisión",
}

# Estado breve para listados compactos.
STATUS_SHORT = {
    "awaiting_payment": "⏳ pago",
    "paid": "💰 pagado",
    "provisioning": "⚙️ proceso",
    "completed": "✅",
    "failed": "❌",
    "cancelled": "🚫",
    "refunded": "↩️",
    "review": "🔍",
}

INVOICE_STATUS_LABELS = {
    "waiting": "⏳ Esperando pago",
    "confirming": "⏳ Confirmando",
    "confirmed": "✔️ Confirmado",
    "sending": "→ Enviando",
    "finished": "✅ Completado",
    "failed": "❌ Fallido",
    "expired": "⌛ Expirado",
    "refunded": "↩️ Reembolsado",
    "partially_paid": "⚠️ Pago parcial",
}


def esc(text: str | None) -> str:
    return html.escape(str(text or ""))


# ------------------------------------------------------------------ estilo
# v1.6.3: estilo «caja» del sistema de diseño (pedido por el propietario):
# pantallas tarjeta con marco ╭───✦ … ╰───✦ y bloques separados por «┈».
# Se usa en tarjetas de campos fijos (bienvenida, dashboard, fichas);
# las listas variables mantienen el encabezado en negrita.
BOX_OPEN = "╭───✦"
BOX_ITEM = "├─"
BOX_CLOSE = "╰───✦"
SEP = "┈" * 14


def box(title: str, items: list[str]) -> str:
    """Tarjeta visual: título con marco y una línea «├─» por campo."""
    lines = [f"{BOX_OPEN} {title}"]
    lines += [f"{BOX_ITEM} {item}" for item in items]
    lines.append(BOX_CLOSE)
    return "\n".join(lines)


async def safe_edit(message: Message, text: str, reply_markup=None) -> None:
    """Edición segura con emojis premium (v1.7.0) e ICONOS premium en los
    botones con degradación automática (v1.8.2).

    v1.7.0 (BUG-C): antes CUALQUIER TelegramBadRequest reenviaba la pantalla
    como mensaje nuevo — incluido «message is not modified» (doble clic sobre
    el mismo botón), que duplicaba pantallas. Ahora:
    - «message is not modified» → se ignora en silencio (pantalla idéntica).
    - «message to edit not found» / «no text to edit» → se envía la pantalla
      como mensaje nuevo (el original no es editable).
    v1.8.2: si la API rechaza el icono premium de un botón (propietario sin
    Telegram Premium), se apagan los iconos para el resto del proceso y se
    reintenta UNA vez con los emojis de vuelta en las etiquetas; si también
    falla, la pantalla viaja como mensaje nuevo (como siempre).
    El texto siempre pasa por pe(): los emojis de la interfaz se envían como
    emojis premium (tg-emoji) con degradación elegante a emoji normal.
    """
    texto = pe(text)
    try:
        await message.edit_text(texto, reply_markup=reply_markup)
        return
    except TelegramBadRequest as exc:
        lowered = str(exc).lower()
        if "message is not modified" in lowered:
            return
        if parece_error_de_icono(exc):
            apagar_iconos()
            reply_markup = markup_sin_iconos(reply_markup)
            try:
                await message.edit_text(texto, reply_markup=reply_markup)
                return
            except TelegramBadRequest as reintento:
                if "message is not modified" in str(reintento).lower():
                    return
        if reply_markup is not None:
            try:
                await message.answer(texto, reply_markup=reply_markup)
            except TelegramBadRequest:
                pass


async def enviar(message: Message, text: str, reply_markup=None) -> None:
    """Envío de un mensaje nuevo con emojis premium + degradación (v1.8.2).

    Equivalente de `safe_edit` para pantallas que se envían como mensaje
    nuevo (/start, /admin, /updateBot, factura, avisos): aplica pe() al texto
    y, si la API rechaza el icono premium de un botón, apaga los iconos y
    reintenta una vez con los emojis de vuelta en las etiquetas.
    """
    texto = pe(text)
    try:
        await message.answer(texto, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if parece_error_de_icono(exc):
            apagar_iconos()
            try:
                await message.answer(texto, reply_markup=markup_sin_iconos(reply_markup))
            except TelegramBadRequest:
                pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def fmt_product_card(p: Product, mock: bool = False, unit_price_cents: int | None = None) -> str:
    """v1.6.4: la ficha muestra ya el precio por unidad (lo que cuesta cada
    proxy por GB/IP), junto al mínimo y al máximo. El valor lo calcula el
    motor EN CADA render con el recargo o el precio directo vigentes:
    cambiar el precio en el panel se refleja al instante (rotativo)."""
    lines = [
        f"<b>🛡 {esc(p.name or p.provider_product_id)}</b>",
        "",
        f"<i>{esc(p.description)}</i>" if p.description else "",
        f"· Unidad: {esc(p.unit)}",
    ]
    if unit_price_cents is not None:
        lines.append(f"· Precio: <b>{fmt_usd(unit_price_cents)}/{esc(p.unit)}</b>")
    lines.append(f"· Cantidad mínima: {p.min_quantity} {esc(p.unit)}")
    if p.max_quantity:
        lines.append(f"· Cantidad máxima: {p.max_quantity} {esc(p.unit)}")
    if unit_price_cents is None:
        lines.append("· El precio final se calcula en el momento de la cotización.")
    else:
        lines.append("· El total exacto se confirma al cotizar.")
    if mock:
        lines.append("\n⚠️ <i>Producto de catálogo simulado (modo demostración).</i>")
    return "\n".join(x for x in lines if x)


# v1.8.4 (marca blanca): traducción comercial de las notas internas del motor
# de precios. Solo se muestran las notas que tienen traducción definida.
NOTAS_COMERCIALES = {
    "precio_ajustado_al_suelo": "Precio promocional aplicado",
}


def fmt_quote(q: Quote, product_name: str) -> str:
    """v1.6.2: cotización minimal — el resumen natural de un checkout:
    producto, cantidad, país/periodo y total. Sin datos técnicos internos
    (recargos, comisiones) ni mención de condiciones."""
    lines = [
        "<b>🧾 Resumen del pedido</b>",
        "",
        f"🛡 Producto: <b>{esc(product_name)}</b>",
        f"📊 Cantidad: <b>{q.quantity} {esc(q.unit_label)}</b>",
    ]
    if q.country:
        lines.append(f"🌍 País: <b>{esc(q.country)}</b>")
    if q.period_days:
        lines.append(f"🗓 Periodo: <b>{q.period_days} días</b>")
    lines.append(f"💰 Total: <b>{fmt_usd(q.total_cents)} USD</b>")
    if q.notes:
        lines.append("")
        # v1.8.4 (marca blanca): las notas internas del motor de precios
        # (códigos como «precio_ajustado_al_suelo») se traducen a lenguaje de
        # tienda oficial; cualquier nota desconocida NO se muestra.
        notas = [NOTAS_COMERCIALES[n] for n in q.notes if n in NOTAS_COMERCIALES]
        if notas:
            lines.append(f"<i>{esc(', '.join(notas))}</i>")
    return "\n".join(lines)


def fmt_order(order: Order, include_status: bool = True, product_name: str | None = None) -> str:
    """v1.5.0: muestra el NOMBRE comercial del producto.

    v1.8.4 (marca blanca): los motivos internos (`review_reason`,
    `failure_reason`) YA NO se muestran al cliente — pueden contener la
    causa operativa real (aprovisionamiento, capacidad) que delataría el
    modelo del negocio. El cliente ve el estado limpio (⏳/🔍/✅) y el
    motivo completo sigue vivo en la base de datos y en el panel admin.
    """
    lines = []
    if include_status:
        lines.append(f"{STATUS_LABELS.get(order.status, order.status)}")
        lines.append("")
    lines.append(f"<b>🧾 Pedido {esc(order.number)}</b>")
    lines += [
        f"· Producto: {esc(product_name or order.provider_product_id)}",
        f"· Cantidad: {order.quantity} {esc(order.unit_label)}",
        f"· Total: {fmt_usd(order.total_cents)}",
    ]
    if order.country:
        lines.append(f"· País: {esc(order.country)}")
    if order.period_days:
        lines.append(f"· Periodo: {order.period_days} días")
    if order.status == "review":
        lines.append("· Tu caso está siendo revisado por el equipo: te "
                     "avisaremos en cuanto esté resuelto.")
    return "\n".join(lines)


def fmt_factura(order: Order, payment, product_name: str | None = None) -> str:
    """v1.6.0: factura alojada de NOWPayments — mensaje estilo BotUlp.

    💳 Factura de pago

    🛡 Producto: Residential Lite
    📊 Cantidad: 5 GB
    💰 Importe: $X.XX USD

    El pago será verificado antes de procesar tu pedido.

    El enlace individual de pago vive en el botón «💳 Pagar ahora» (la
    página de NOWPayments). NADA de direcciones de wallet, importes en
    cripto ni instrucciones de transferencia dentro de Telegram: la
    criptomoneda se elige en la propia página de la factura.
    """
    from app.bot import texts

    lines = [
        "<b>💳 Factura de pago</b>",
        "",
        f"🛡 Producto: <b>{esc(product_name or order.provider_product_id)}</b>",
        f"📊 Cantidad: <b>{order.quantity} {esc(order.unit_label)}</b>",
    ]
    if order.country:
        lines.append(f"🌍 País: <b>{esc(order.country)}</b>")
    if order.period_days:
        lines.append(f"🗓 Periodo: <b>{order.period_days} días</b>")
    lines.append(f"💰 Importe: <b>{fmt_usd(int(payment.price_amount_usd_cents))} USD</b>")
    if payment.pay_currency:
        lines.append(f"💱 Moneda: <b>{esc(currency_label(payment.pay_currency))}</b>")
    lines += [
        "",
        texts.FACTURA_NOTE,
        "",
        f"<i>Pedido {esc(order.number)}</i>",
    ]
    return "\n".join(lines)


def fmt_delivery(order: Order, result: dict | None) -> str:
    """v1.8.4 (marca blanca): la entrega muestra SOLO lo que el cliente
    necesita usar (líneas, GB, notas propias del negocio). Nada de
    identificadores del upstream (plan_id) ni volcados crudos de datos."""
    header = f"<b>🛡 Entrega del pedido {esc(order.number)}</b>\n"
    if not result:
        return header + "\nEl pedido no tiene entrega registrada todavía."
    kind = result.get("kind")
    if kind == "plan":
        lines = [header, "", box("⚡ Plan activo", [
            f"Producto: {order.quantity} {esc(order.unit_label)}",
            f"GB restantes: {result['gb_left']}" if result.get("gb_left") is not None else "GB: sincronizando",
        ] + ([f"Nota: {esc(result['note'])}"] if result.get("note") else []))]
        lines += [
            "",
            "🔑 <i>Genera tus líneas cuando quieras: es gratis y repetible; "
            "solo se consume tráfico al usarlas.</i>",
        ]
        return "\n".join(lines)
    if kind == "proxies":
        proxies = result.get("proxies") or []
        lines = [header, "", "<b>🌐 IPs dedicadas entregadas</b>", ""]
        for p in proxies[:10]:
            lines.append(
                f"<code>{esc(p.get('host'))}:{esc(p.get('port'))}:{esc(p.get('user'))}:{esc(p.get('pass'))}</code>"
            )
        if len(proxies) > 10:
            lines.append(f"… y {len(proxies) - 10} más.")
        return "\n".join(lines)
    if kind == "pending_delivery":
        return header + "\n⏳ Entrega en preparación; recibirás una notificación cuando esté lista."
    # v1.8.4 (marca blanca): un formato inesperado nunca viaja crudo al chat
    # del cliente (podría exponer identificadores internos): texto de tienda.
    return header + (
        "\n⚠️ Tu entrega quedó registrada pero necesita una revisión manual: "
        "escríbenos al contacto y la resolveremos de inmediato."
    )


def _texto_de_linea(line) -> str:
    """Una línea de proxy como texto host:puerto:usuario:contraseña."""
    if isinstance(line, str):
        return line
    return f"{line.get('host')}:{line.get('port')}:{line.get('user')}:{line.get('pass')}"


def fmt_lines(lines: list, label: str = "", sticky_note: str = "") -> str:
    """v1.8.3: entrega de líneas con su configuración (tipo y sesión).

    `label` es «rotativa» (rotación global) o el código del país;
    `sticky_note` describe el comportamiento («IP fija» / «IP cambiante»).
    Cada proxy viaja en su PROPIO <code> con parse_mode HTML (petición del
    propietario): un toque sobre una línea la copia completa, sin arrastrar
    a las demás. Antes iban todas dentro de un único bloque <pre>."""
    if not lines:
        return "⚠️ No se generaron líneas. Inténtalo de nuevo."
    body = "\n".join(
        f"<code>{esc(_texto_de_linea(line))}</code>" for line in lines[:20]
    )
    head = "🔑 <b>Líneas generadas</b>"
    meta: list[str] = []
    if label and label != "rotativa":
        meta.append(f"🌍 País: <b>{esc(label)}</b>")
    elif label == "rotativa":
        meta.append("🔄 Modo: <b>rotativa global</b>")
    if sticky_note:
        meta.append(f"⚙️ Sesión: <b>{esc(sticky_note)}</b>")
    return (
        f"{head}\n" + "\n".join(meta) + "\n\n"
        f"{body}\n\n"
        "♻️ <i>Puedes generar líneas nuevas cuando quieras desde «Mis proxies».</i>"
    )
