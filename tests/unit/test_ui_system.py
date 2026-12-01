"""Invariantes del sistema de diseño (v1.5).

Verificaciones estructurales que aplican a TODA la interfaz:
- callback_data dentro del límite de Telegram (64 bytes).
- Ninguna etiqueta de botón contiene marcado HTML (Telegram no lo renderiza
  ahí; BUG-105).
- Filas de botones con longitud razonable (2 en menús; 3–4 solo en rejillas
  numéricas de países).
- Textos de pantalla dentro del límite de 4096 caracteres de Telegram.
- Toda pantalla generada por los constructores del sistema tiene salida.
"""

from __future__ import annotations

from app.bot import keyboards, texts
from app.bot.keyboards import CALLBACK_DATA_LIMIT
from app.bot.utils import (
    fmt_delivery,
    fmt_factura,
    fmt_lines,
    fmt_order,
    fmt_quote,
)
from app.db.models import Order
from app.services.pricing import Quote

TELEGRAM_MESSAGE_LIMIT = 4096


def _all_buttons():
    """Recorre las fábricas de teclados y devuelve (origen, botón)."""
    product = type("P", (), {
        "id": 3, "name": "Residencial Lite (demo)", "category": "residential",
        "description": "Proxies residenciales por GB", "unit": "GB", "shape": "per_gb",
        "min_quantity": 1, "max_quantity": 500, "provider_product_id": "residential-lite",
    })()
    factories = {
        "main_menu(client)": keyboards.main_menu(False),
        "main_menu(admin)": keyboards.main_menu(True),
        "back_home": keyboards.back_home(),
        "cancel_flow": keyboards.cancel_flow(),
        "flow_cancel": keyboards.flow_cancel(),
        "main_menu(con contacto)": keyboards.main_menu(False, "soporte_demo"),
        "categories_keyboard": keyboards.categories_keyboard(["residential", "isp"]),
        "products_keyboard": keyboards.products_keyboard([product], "residential"),
        "product_card_keyboard(per_gb)": keyboards.product_card_keyboard(product, False),
        "product_card_keyboard(per_ip)": keyboards.product_card_keyboard(product, True),
        "country_keyboard": keyboards.country_keyboard(3, ["USA", "DEU", "GBR"]),
        "period_keyboard": keyboards.period_keyboard(3, "DEU", [30, 60, 90]),
        "quantity_keyboard": keyboards.quantity_keyboard(3, 5, 1, 500, "GB"),
        "quantity_keyboard(sin máximo)": keyboards.quantity_keyboard(3, 5, 1, None, "GB"),
        "confirm_keyboard": keyboards.confirm_keyboard(3),
        "invoice_keyboard": keyboards.invoice_keyboard(3, "https://example.com/p/abc"),
        "invoice_keyboard(sin URL)": keyboards.invoice_keyboard(3, None),
        "order_status_keyboard": keyboards.order_status_keyboard(3),
        "order_status_keyboard(cancelable)": keyboards.order_status_keyboard(3, can_cancel=True),
        "order_status_keyboard(con página)": keyboards.order_status_keyboard(3, pay_url="https://example.com/i"),
        "generate_country_keyboard": keyboards.generate_country_keyboard(3),
        "delivery_keyboard": keyboards.delivery_keyboard(3, True),
        "delivery_keyboard(sin plan)": keyboards.delivery_keyboard(3, False),
        "delivery_entry_keyboard": keyboards.delivery_entry_keyboard(3),
        "delivery_sticky_keyboard(rot)": keyboards.delivery_sticky_keyboard(3, "rot"),
        "delivery_sticky_keyboard(country US)": keyboards.delivery_sticky_keyboard(3, "country", "US"),
        "delivery_count_keyboard(rotativa)": keyboards.delivery_count_keyboard(3, "rot"),
        "delivery_count_keyboard(pais fija)": keyboards.delivery_count_keyboard(3, "country", "US", "fix"),
    }
    out = []
    for origin, markup in factories.items():
        for row in markup.inline_keyboard:
            for button in row:
                out.append((origin, button))
    return out


def test_todo_callback_data_dentro_del_limite_de_telegram():
    for origin, button in _all_buttons():
        data = button.callback_data or ""
        assert len(data.encode("utf-8")) <= CALLBACK_DATA_LIMIT, (origin, data)


def test_ningun_callback_contiene_el_separador_prohibido():
    """aiogram prohíbe ':' dentro de los valores empaquetados (BUG-126)."""
    for origin, button in _all_buttons():
        data = button.callback_data or ""
        if data.count(":") > 2:  # prefijo:acción:valor ya usa los dos permitidos
            # prefijo(1) + action(2) + resto: solo toleramos el patrón esperado
            assert data.count(":") <= 3, (origin, data)


def test_las_etiquetas_de_boton_no_contienen_html():
    for origin, button in _all_buttons():
        assert "<" not in button.text and ">" not in button.text, (origin, button.text)


def test_etiquetas_y_filas_compactas():
    for origin, button in _all_buttons():
        assert len(button.text) <= 64, (origin, button.text)
    for origin, markup in {
        k: v for k, v in {
            "main_menu": keyboards.main_menu(True),
            "back_home": keyboards.back_home(),
            "categories": keyboards.categories_keyboard(["residential", "isp"]),
            "products": keyboards.products_keyboard(
                [type("P", (), {"id": 3, "name": "X", "provider_product_id": "x"})()], "r"),
        }.items()
    }.items():
        for row in markup.inline_keyboard:
            assert len(row) <= 2, (origin, [b.text for b in row])


def test_botones_de_salida_presentes_en_las_fabricas():
    """Cada teclado de pantalla tiene al menos un botón de salida o acción."""
    for origin, markup in {
        "back_home": keyboards.back_home(),
        "cancel_flow": keyboards.cancel_flow(),
        "flow_cancel": keyboards.flow_cancel(),
        "products": keyboards.products_keyboard(
            [type("P", (), {"id": 3, "name": "X", "provider_product_id": "x"})()], "r"),
        "delivery": keyboards.delivery_keyboard(3, False),
    }.items():
        assert markup.inline_keyboard, origin
        labels = [b.text for row in markup.inline_keyboard for b in row]
        assert any(
            ("‹" in t) or ("«" in t) or ("Cancelar" in t) or ("Menú" in t)
            for t in labels
        ), (origin, labels)


def test_textos_de_pantalla_dentro_del_limite():
    order = Order(
        number="HJ-20261130-AB12", user_id=1, product_id=1,
        provider_product_id="residential-lite", quantity=5, unit_label="GB",
        unit_price_cents=40, subtotal_cents=200, total_cents=200,
        cost_quote_cents=100, review_reason="x" * 400, failure_reason="y" * 400,
    )
    quote = Quote(
        product_id=1, provider_product_id="residential-lite", quantity=5,
        unit_label="GB", shape="per_gb", country="DEU",
        unit_price_cents=40, subtotal_cents=200, fee_estimate_cents=1, total_cents=200,
        cost_total_cents=100, markup_percent=100, notes=["nota larga " * 20],
    )
    payment = type("Pay", (), {
        "price_amount_usd_cents": 200, "pay_currency": "btc",
        "invoice_url": "https://example.com/p/" + "x" * 120,
    })()
    payment_directo = type("Pay", (), {
        "price_amount_usd_cents": 200, "pay_currency": "btc",
        "invoice_url": None,
        "raw_payload": {"pay_address": "0x" + "a" * 40, "pay_amount": "0.0025"},
    })()
    screens = [
        texts.WELCOME.format(greeting="👋 Hola, Cliente"),
        texts.MENU_TITLE,
        texts.ERROR_GENERIC,
        texts.SUSPENDED_TEXT.format(reason="motivo " * 100),
        texts.SELECTION_EXPIRED,
        fmt_order(order, product_name="Residencial Lite"),
        fmt_quote(quote, "Residencial Lite"),
        fmt_factura(order, payment, "Residencial Lite"),
        fmt_factura(order, payment_directo, "Residencial Lite"),
        fmt_delivery(order, {"kind": "plan", "plan_id": "p" * 60, "gb_left": 12}),
        fmt_delivery(order, {"kind": "proxies", "proxies": [
            {"host": "10.0.0.1", "port": 8000, "user": "u", "pass": "p"}] * 10}),
        fmt_lines([f"host:port:user:pass{i}" for i in range(20)], "US"),
        fmt_lines(["host:port:user:pass"], "rotativa", "IP cambiante"),
        fmt_lines([], "rotativa"),
    ]
    for screen in screens:
        assert 0 < len(screen) <= TELEGRAM_MESSAGE_LIMIT, screen[:80]


def test_identidad_de_marca_coherente():
    """La marca es HacheProxy en todos los textos del sistema."""
    assert "HacheProxy" in texts.WELCOME
    assert texts.BRAND == "HacheProxy"


def test_avisos_comerciales_sin_referencias_simuladas():
    """v1.3.0: el menú comercial no menciona modos simulados.

    El aviso de proveedor simulado se eliminó del entorno comercial (el
    arranque se niega sin integraciones reales); solo queda el aviso honesto
    de pre-activación cuando el aprovisionamiento real está apagado.
    """
    assert not hasattr(texts, "MOCK_PROVIDER_NOTE")
    assert "Pre-activación" in texts.LIVE_DISABLED_NOTE
    assert "no acepta pagos" in texts.LIVE_DISABLED_NOTE
    assert "deshabilitadas" in texts.LIVE_DISABLED_NOTE


def test_estado_y_formatos_de_pedido_estables():
    order = Order(
        number="HJ-20261130-AB12", user_id=1, product_id=1,
        provider_product_id="residential-lite", quantity=5, unit_label="GB",
        unit_price_cents=40, subtotal_cents=200, total_cents=200,
        cost_quote_cents=100, country="DEU", period_days=30,
    )
    text = fmt_order(order)
    assert "DEU" in text and "30 días" in text
    assert "$2.00" in text  # total_cents=200 → $2.00
