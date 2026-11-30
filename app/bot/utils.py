"""Utilidades del bot: edición segura, escape HTML y render de textos de negocio."""

from __future__ import annotations

import html
from datetime import datetime, timezone

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message

from app.db.models import Order, Product
from app.money import fmt_usd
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


def fmt_product_card(p: Product) -> str:
    lines = [
        f"<b>{esc(p.name or p.provider_product_id)}</b>",
        "",
        f"<i>{esc(p.description)}</i>" if p.description else "",
        f"• Unidad: {esc(p.unit)}",
        f"• Cantidad mínima: {p.min_quantity} {esc(p.unit)}",
    ]
    if p.max_quantity:
        lines.append(f"• Cantidad máxima: {p.max_quantity} {esc(p.unit)}")
    lines.append("• El precio final se calcula en el momento de la cotización.")
    return "\n".join(x for x in lines if x)


def fmt_quote(q: Quote, product_name: str, terms_version: str) -> str:
    lines = [
        "<b>Resumen del pedido</b>",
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
        f"Precio total: <b>{fmt_usd(q.total_cents)}</b> (USD)",
        f"≈ {fmt_usd(q.unit_price_cents)} por {esc(q.unit_label)}",
        "",
        f"Recargo aplicado: {q.markup_percent}% sobre el costo del proveedor",
        f"Comisión estimada de la pasarela: {fmt_usd(q.fee_estimate_cents)}",
        "",
        f"Términos: versión {esc(terms_version)}. Al continuar aceptas las "
        "condiciones de uso y el uso legítimo del servicio.",
    ]
    if q.notes:
        lines.append(f"<i>({esc(', '.join(q.notes))})</i>")
    return "\n".join(lines)


def fmt_order(order: Order, include_status: bool = True) -> str:
    lines = [f"<b>Pedido {esc(order.number)}</b>"]
    if include_status:
        lines.insert(0, STATUS_LABELS.get(order.status, order.status))
    lines += [
        f"• Producto: {esc(order.provider_product_id)}",
        f"• Cantidad: {order.quantity} {esc(order.unit_label)}",
        f"• Total: {fmt_usd(order.total_cents)}",
    ]
    if order.review_reason:
        lines.append(f"• Revisión: {esc(order.review_reason)}")
    if order.failure_reason:
        lines.append(f"• Detalle: {esc(order.failure_reason)}")
    return "\n".join(lines)


def fmt_delivery(order: Order, result: dict | None) -> str:
    if not result:
        return "El pedido no tiene entrega registrada todavía."
    kind = result.get("kind")
    if kind == "plan":
        lines = [
            f"<b>Plan activo</b> — {order.quantity} {esc(order.unit_label)}",
        ]
        if result.get("gb_left") is not None:
            lines.append(f"• GB restantes: {result['gb_left']}")
        lines.append(f"• Plan: <code>{esc(result.get('plan_id') or 'pendiente')}</code>")
        lines.append(f"• {esc(result.get('note', ''))}")
        return "\n".join(lines)
    if kind == "proxies":
        proxies = result.get("proxies") or []
        lines = ["<b>IPs dedicadas entregadas</b>", ""]
        for p in proxies[:10]:
            lines.append(
                f"<code>{esc(p.get('host'))}:{esc(p.get('port'))}:{esc(p.get('user'))}:{esc(p.get('pass'))}</code>"
            )
        if len(proxies) > 10:
            lines.append(f"… y {len(proxies) - 10} más.")
        return "\n".join(lines)
    if kind == "pending_delivery":
        return "Entrega en preparación; se notificará cuando esté lista."
    return "<pre>" + esc(str(result)[:1500]) + "</pre>"


def fmt_lines(lines: list, country: str) -> str:
    if not lines:
        return "No se generaron líneas. Intenta de nuevo o contacta soporte."
    body = "\n".join(
        line if isinstance(line, str) else
        f"{line.get('host')}:{line.get('port')}:{line.get('user')}:{line.get('pass')}"
        for line in lines[:20]
    )
    return f"<b>Líneas ({esc(country)})</b>\n<pre>{esc(body)}</pre>"
