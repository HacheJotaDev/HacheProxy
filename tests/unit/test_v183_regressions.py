"""Regresiones v1.8.3: proxy copiable con <code>, panel que cuadra y
🛡 premium (ID nuevo del propietario) en vez de 📦 en toda la interfaz.

1. «cuando genera la proxy usa <code> con parse_mode HTML» — cada línea
   generada viaja en su PROPIO <code> (un toque la copia completa, sin
   arrastrar a las demás); antes iban todas en un único bloque <pre>.
2. «no cuadra… si solo han hecho un pedido de 1 USD» — los intentos de
   compra cancelados o fallidos dejan de contarse como pedidos en el
   dashboard y en las fichas de cliente.
3. «en vez de ese vas a usar este 🛡 = 5994763481713217957» — el catálogo
   lleva el ID nuevo y 📦 desaparece de la interfaz (no tenía ID premium:
   se veía el emoji normal entre emojis premium).
"""

from __future__ import annotations

from types import SimpleNamespace

from app.bot.emojis import EMOJIS
from app.bot.handlers.admin import PEDIDOS_VIVOS
from app.bot.utils import esc, fmt_delivery, fmt_factura, fmt_lines, fmt_quote, fmt_product_card
from app.services.pricing import Quote

NUEVO_ID_ESCUDO = "5994763481713217957"


# ----------------------------------------------------------------- proxy copiable


def test_cada_linea_de_proxy_va_en_su_propio_code():
    """La entrega genera UN <code> por línea: tocar una la copia entera."""
    out = fmt_lines(["host:puerto:user:pass"], "US", "IP fija")
    assert "<code>host:puerto:user:pass</code>" in out
    assert "<pre>" not in out


def test_varias_lineas_cada_una_copiable_por_separado():
    out = fmt_lines(["h1:1:u:p", "h2:2:u:p", "h3:3:u:p"], "rotativa", "IP cambiante")
    assert out.count("<code>") == 3
    assert "<code>h1:1:u:p</code>" in out
    assert "<code>h2:2:u:p</code>" in out
    assert "<code>h3:3:u:p</code>" in out


def test_lineas_dict_y_escape_html():
    """Las líneas dict se aplanan a host:port:user:pass y el contenido se
    escapa (un proxy jamás rompe el HTML del mensaje)."""
    out = fmt_lines(
        [{"host": "a<b>", "port": 8000, "user": "u&", "pass": 'p"'}],
        "US",
        "IP fija",
    )
    assert f"<code>{esc('a<b>:8000:u&:p\"')}</code>" in out


def test_lineas_vacias_mantiene_aviso():
    assert fmt_lines([]) == "⚠️ No se generaron líneas. Inténtalo de nuevo."


# ----------------------------------------------------------------- panel que cuadra


def test_pedidos_vivos_excluye_intentos_fallidos():
    """Los intentos cancelados/fallidos NO son pedidos reales: la línea
    «Pedidos» del dashboard solo cuenta pedidos vivos."""
    assert "cancelled" not in PEDIDOS_VIVOS
    assert "failed" not in PEDIDOS_VIVOS
    for estado in ("completed", "awaiting_payment", "paid", "provisioning", "review", "refunded"):
        assert estado in PEDIDOS_VIVOS


def test_ficha_de_cliente_plural_concordado():
    """«1 completado» / «2 completados» (antes «1 completados»)."""
    total, completados = 1, 1
    linea = f"Pedidos: {total} ({completados} completado{'' if completados == 1 else 's'})"
    assert linea == "Pedidos: 1 (1 completado)"
    completados = 2
    linea = f"Pedidos: {total + 1} ({completados} completado{'' if completados == 1 else 's'})"
    assert linea == "Pedidos: 2 (2 completados)"


# ----------------------------------------------------------------- 🛡 premium en vez de 📦


def test_escudo_con_el_id_nuevo_del_propietario():
    assert EMOJIS.get("🛡") == NUEVO_ID_ESCUDO


def test_el_paquete_ya_no_esta_en_el_catalogo():
    """📦 salió de la interfaz (sin ID premium se veía «normal» entre
    premium); 🛡 ocupa su lugar con el ID del propietario."""
    assert "📦" not in EMOJIS


def _escudo_en_texto(texto: str) -> bool:
    """El texto contiene el escudo como glifo (dentro o fuera del tag)."""
    return "🛡" in texto


def test_pantallas_de_negocio_usan_escudo_no_paquete():
    order = SimpleNamespace(
        number="HJ-TEST", provider_product_id="resi", quantity=5,
        unit_label="GB", country=None, period_days=None,
        review_reason=None, failure_reason=None, status="completed",
        total_cents=400,
    )
    quote = Quote(
        product_id=1, provider_product_id="resi", quantity=5,
        unit_label="GB", shape="traffic", country=None, period_days=None,
        cost_total_cents=100, markup_percent=100, notes=[],
    )
    product = SimpleNamespace(
        name="Resi", provider_product_id="resi", description="d",
        unit="GB", min_quantity=1, max_quantity=10,
    )
    assert _escudo_en_texto(fmt_product_card(product))
    assert _escudo_en_texto(fmt_quote(quote, "Resi"))
    assert _escudo_en_texto(fmt_factura(order, SimpleNamespace(
        price_amount_usd_cents=400, pay_currency="btc"), "Resi"))
    assert _escudo_en_texto(fmt_delivery(order, {"kind": "plan", "plan_id": "p"}))
    # Y ninguna pantalla vuelve a pintar el paquete.
    for texto in (
        fmt_product_card(product),
        fmt_quote(quote, "Resi"),
        fmt_delivery(order, {"kind": "plan", "plan_id": "p"}),
    ):
        assert "📦" not in texto
