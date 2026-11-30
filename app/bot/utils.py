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


async def safe_edit(message: Message, text: str, reply_markup=None) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest:
        # Contenido idéntico o mensaje no editable: enviar nuevo si hay markup nuevo
        if reply_markup is not None:
            try:
                await message.answer(text, reply_markup=reply_markup)
            except TelegramBadRequest:
                pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def fmt_product_card(p: Product, mock: bool = False) -> str:
    lines = [
        f"<b>📦 {esc(p.name or p.provider_product_id)}</b>",
        "",
        f"<i>{esc(p.description)}</i>" if p.description else "",
        f"· Unidad: {esc(p.unit)}",
        f"· Cantidad mínima: {p.min_quantity} {esc(p.unit)}",
    ]
    if p.max_quantity:
        lines.append(f"· Cantidad máxima: {p.max_quantity} {esc(p.unit)}")
    lines.append("· El precio final se calcula en el momento de la cotización.")
    if mock:
        lines.append("\n⚠️ <i>Producto de catálogo simulado (modo demostración).</i>")
    return "\n".join(x for x in lines if x)


def fmt_quote(q: Quote, product_name: str, terms_version: str) -> str:
    lines = [
        "<b>🧾 Resumen del pedido</b>",
        "",
        f"Producto: <b>{esc(product_name)}</b>",
        f"Cantidad: <b>{q.quantity} {esc(q.unit_label)}</b>",
    ]
    if q.country:
        lines.append(f"País: <b>{esc(q.country)}</b>")
    if q.period_days:
        lines.append(f"Periodo: <b>{q.period_days} días</b>")
    lines += [
        "",
        f"Precio total: <b>{fmt_usd(q.total_cents)}</b> USD",
        f"≈ {fmt_usd(q.unit_price_cents)} por {esc(q.unit_label)}",
        "",
        "<b>Detalle</b>",
        f"· Recargo aplicado: {q.markup_percent}% sobre el costo del proveedor",
        f"· Comisión estimada de la pasarela: {fmt_usd(q.fee_estimate_cents)}",
        "",
        f"Condiciones: versión {esc(terms_version)}. Al continuar aceptas las "
        "condiciones de uso y el uso legítimo del servicio.",
    ]
    if q.notes:
        lines.append(f"<i>({esc(', '.join(q.notes))})</i>")
    return "\n".join(lines)


def fmt_order(order: Order, include_status: bool = True) -> str:
    lines = []
    if include_status:
        lines.append(f"{STATUS_LABELS.get(order.status, order.status)}")
        lines.append("")
    lines.append(f"<b>Pedido {esc(order.number)}</b>")
    lines += [
        f"· Producto: {esc(order.provider_product_id)}",
        f"· Cantidad: {order.quantity} {esc(order.unit_label)}",
        f"· Total: {fmt_usd(order.total_cents)}",
    ]
    if order.country:
        lines.append(f"· País: {esc(order.country)}")
    if order.period_days:
        lines.append(f"· Periodo: {order.period_days} días")
    if order.review_reason:
        lines.append(f"· Revisión: {esc(order.review_reason)}")
    if order.failure_reason:
        lines.append(f"· Detalle: {esc(order.failure_reason)}")
    return "\n".join(lines)


def fmt_invoice(payment) -> str:
    """Bloque de pago: factura alojada (URL) o pago directo (dirección).

    v1.2.0: sin PUBLIC_BASE_URL se emite un pago directo: no hay página
    alojada, se muestra la dirección y el importe exacto en la moneda
    elegida. La dirección se guarda en raw_payload (nada de claves).
    """
    is_direct = not payment.invoice_url
    raw = getattr(payment, "raw_payload", None) or {}
    # v1.4.0 (BUG-05): importe en USD + cantidad en cripto con MONEDA y RED
    # identificadas sin ambigüedad (usdtbsc → USDT · BSC (BEP20)).
    coin = currency_label(payment.pay_currency or "") if payment.pay_currency else ""
    lines = [
        (
            "<b>💳 Pago directo generado</b>" if is_direct
            else "<b>💳 Factura generada</b>"
        ),
        f"· Importe: <b>{fmt_usd(int(payment.price_amount_usd_cents))} USD</b>"
        + (f" pagaderos en <b>{esc(coin)}</b>" if coin else ""),
    ]
    if is_direct:
        address = raw.get("pay_address")
        pay_amount = raw.get("pay_amount")
        if address:
            lines.append(f"· Dirección de pago: <code>{esc(str(address))}</code>")
        if pay_amount is not None:
            lines.append(
                f"· Envía exactamente: <b>{esc(str(pay_amount))} "
                f"{esc((payment.pay_currency or '').upper())}</b> "
                f"({esc(coin)}) — red incluida en la moneda elegida"
            )
        lines.append(
            "\n⚠️ Envía el importe EXACTO a esa dirección en una sola "
            "transacción. Importe y cantidad son cosas distintas: el importe "
            "va en USD y la cantidad en cripto depende de la cotización al "
            "pagar. Un pago por debajo del mínimo de la pasarela queda en "
            "revisión (nunca se entrega por un pago incompleto)."
        )
        return "\n".join(lines)
    if payment.invoice_url:
        lines.append(f"\n<a href=\"{esc(payment.invoice_url)}\">➡️ Abrir página de pago</a>")
    lines.append(
        "\nEl pago se verifica automáticamente con NOWPayments (webhook firmado "
        "y consulta oficial). No envíes capturas de pantalla: no son confirmación."
    )
    return "\n".join(lines)


def fmt_delivery(order: Order, result: dict | None) -> str:
    header = f"<b>📦 Entrega del pedido {esc(order.number)}</b>\n"
    if not result:
        return header + "\nEl pedido no tiene entrega registrada todavía."
    kind = result.get("kind")
    if kind == "plan":
        lines = [header, f"Plan activo · {order.quantity} {esc(order.unit_label)}"]
        if result.get("gb_left") is not None:
            lines.append(f"· GB restantes: {result['gb_left']}")
        lines.append(f"· Plan: <code>{esc(result.get('plan_id') or 'pendiente')}</code>")
        if result.get("note"):
            lines.append(f"· {esc(result['note'])}")
        return "\n".join(lines)
    if kind == "proxies":
        proxies = result.get("proxies") or []
        lines = [header, "<b>IPs dedicadas entregadas</b>", ""]
        for p in proxies[:10]:
            lines.append(
                f"<code>{esc(p.get('host'))}:{esc(p.get('port'))}:{esc(p.get('user'))}:{esc(p.get('pass'))}</code>"
            )
        if len(proxies) > 10:
            lines.append(f"… y {len(proxies) - 10} más.")
        return "\n".join(lines)
    if kind == "pending_delivery":
        return header + "\nEntrega en preparación; recibirás una notificación cuando esté lista."
    return header + "\n<pre>" + esc(str(result)[:1500]) + "</pre>"


def fmt_lines(lines: list, country: str) -> str:
    if not lines:
        return "No se generaron líneas. Inténtalo de nuevo o contacta con soporte."
    body = "\n".join(
        line if isinstance(line, str) else
        f"{line.get('host')}:{line.get('port')}:{line.get('user')}:{line.get('pass')}"
        for line in lines[:20]
    )
    return f"<b>🔑 Líneas generadas ({esc(country)})</b>\n<pre>{esc(body)}</pre>"
