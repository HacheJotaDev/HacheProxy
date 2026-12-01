"""Regresiones v1.8.2 — iconos premium en BOTONES + 3.ª tanda de emojis.

- ICONOS (Bot API 9.4, feb 2026): `btn()` convierte el emoji inicial de la
  etiqueta en `icon_custom_emoji_id` y la etiqueta queda limpia (sin emoji
  doble); las etiquetas sin emoji del catálogo pasan intactas.
- ICONOS-D: `markup_sin_iconos()` degrada el markup devolviendo cada emoji a
  su etiqueta, conservando callback_data/url (fallback si la API rechaza).
- EMOJIS: la 3.ª tanda del propietario existe (con variantes U+FE0F), 📅 usa
  el ID corregido y los gemelos visuales tienen su alias.
- PE: `pe()` es IDEMPOTENTE — dos pasadas nunca anidan etiquetas.
"""

from __future__ import annotations

import pytest

from app.bot.emojis import EMOJIS, emoji_de_id, emoji_inicial, pe
from app.bot.icons import (
    ICONOS_ACTIVOS,
    boton_premium,
    markup_sin_iconos,
    parece_error_de_icono,
)
from app.bot.keyboards import btn, kb

pytestmark = pytest.mark.skipif(
    not ICONOS_ACTIVOS,
    reason="la versión de aiogram instalada no soporta icon_custom_emoji_id (Bot API 9.4)",
)


# ============================================================ iconos en botones


def test_boton_convierte_emoji_inicial_en_icono_premium():
    b = btn("🛒 Comprar proxies", "menu:buy:")
    assert b.icon_custom_emoji_id == EMOJIS["🛒"]
    assert b.text == "Comprar proxies"
    assert b.callback_data == "menu:buy:"


def test_boton_url_con_icono_premium():
    b = boton_premium("💳 Pagar ahora", url="https://example.com/p/abc")
    assert b.icon_custom_emoji_id == EMOJIS["💳"]
    assert b.text == "Pagar ahora"
    assert b.url == "https://example.com/p/abc"


@pytest.mark.parametrize("etiqueta", [
    "‹ Panel",
    "‹ Productos",
    "« Volver al menú",
    "✕ Cancelar compra",
    "✓ Cotizar y continuar",
    "✓ 5 GB",
    "Siguiente ›",
    " pág 1/2 ",
    "5 GB",
    "🇺🇸US",
    "🇪🇸ES",
])
def test_boton_sin_emoji_del_catalogo_queda_intacto(etiqueta):
    b = btn(etiqueta, "x")
    assert b.text == etiqueta
    assert b.icon_custom_emoji_id is None


def test_boton_con_tilde_no_se_confunde():
    """«✏️ Recargo global» (✏️ SÍ tiene ID) vs «✕ Cancelar» (no tiene)."""
    b = btn("✏️ Recargo global", "x")
    assert b.icon_custom_emoji_id == EMOJIS["✏️"]
    assert b.text == "Recargo global"


def test_markup_sin_iconos_restaura_etiquetas_y_datos():
    markup = kb([
        [btn("🛒 Comprar proxies", "menu:buy")],
        [boton_premium("💳 Pagar ahora", url="https://example.com")],
        [btn("‹ Panel", "adm:dash")],
    ])
    degradado = markup_sin_iconos(markup)
    filas = degradado.inline_keyboard
    assert filas[0][0].text == "🛒 Comprar proxies"
    assert filas[0][0].icon_custom_emoji_id is None
    assert filas[0][0].callback_data == "menu:buy"
    assert filas[1][0].text == "💳 Pagar ahora"
    assert filas[1][0].url == "https://example.com"
    assert filas[1][0].icon_custom_emoji_id is None
    assert filas[2][0].text == "‹ Panel"
    # el markup original no se muta (es una copia)
    assert markup.inline_keyboard[0][0].text == "Comprar proxies"


def test_markup_none_y_variante_fe0f_en_degradacion():
    assert markup_sin_iconos(None) is None
    # el icono de ⚡ (clave sin FE0F) también se degrada a su glyph
    b = btn("⚡ Proxies rápidos", "x")
    degradado = markup_sin_iconos(kb([[b]]))
    assert degradado.inline_keyboard[0][0].text == "⚡ Proxies rápidos"


def test_parece_error_de_icono():
    assert parece_error_de_icono(Exception("Bad Request: BUTTON_ICON_INVALID"))
    assert parece_error_de_icono(Exception("can not use custom emoji in button"))
    assert parece_error_de_icono(Exception("BUTTON_ICON_PREMIUM_REQUIRED"))
    assert not parece_error_de_icono(Exception("message is not modified"))
    assert not parece_error_de_icono(Exception("message to edit not found"))


def test_emoji_inicial_y_emoji_de_id():
    assert emoji_inicial("🛒 Comprar proxies") == "🛒"
    assert emoji_inicial("‹ Panel") is None
    assert emoji_inicial("") is None
    assert emoji_de_id(EMOJIS["🛒"]) == "🛒"


# ============================================================ 3.ª tanda + alias


def test_tercera_tanda_de_emojis_premium_con_variantes():
    """Los IDs nuevos existen, con la variante correcta en cada dirección."""
    pares = {
        "🕔": "5258419835922030550",
        "ℹ️": "5258503720928288433",
        "⌛": "5386367538735104399",
        "⌨": "5877396173135811032",
        "⏸": "5359543311897998264",
        "🌎": "5224450179368767019",
        "💵": "5967390100357648692",
        "🛟": "5195429725299822972",
        "🧱": "5436275698664759373",
        "🧾": "5444856076954520455",
        "📅": "5967412305338568701",  # ID corregido por el propietario
    }
    for emoji, eid in pares.items():
        assert EMOJIS.get(emoji) == eid, f"ID incorrecto para {emoji!r}"
        if "\ufe0f" in emoji:
            assert EMOJIS.get(emoji.replace("\ufe0f", "")) == eid, (
                f"falta variante sin FE0F de {emoji!r}"
            )
        else:
            assert EMOJIS.get(emoji + "\ufe0f") == eid, (
                f"falta variante con FE0F de {emoji!r}"
            )


def test_alias_de_gemelos_visuales():
    """🔍/🔎, 🌍/🌎, 🗓️/📅, 🔐/🔒 y 📋/📄 comparten ID (gemelos visuales)."""
    pares = {
        "🔍": "5429571366384842791",   # ← 🔎
        "🌍": "5224450179368767019",   # ← 🌎
        "🗓️": "5967412305338568701",   # ← 📅
        "🔐": "5832546462478635761",   # ← 🔒
        "📋": "5956561916573782596",   # ← 📄
    }
    for emoji, eid in pares.items():
        assert EMOJIS.get(emoji) == eid, f"alias incorrecto para {emoji!r}"
        if "\ufe0f" in emoji:
            assert EMOJIS.get(emoji.replace("\ufe0f", "")) == eid
        else:
            assert EMOJIS.get(emoji + "\ufe0f") == eid


# ============================================================ pe() idempotente


def test_pe_es_idempotente():
    raw = "🛒 <b>Productos</b> — ⚡ y 📅, doble 🌍 🔍 y ⏳ (sin ID)"
    una = pe(raw)
    assert pe(una) == una, "pe() debe ser idempotente"
    # cada emoji del catálogo va envuelto UNA sola vez (🛒 ⚡ 📅 🌍 🔍;
    # ⏳ no tiene ID y queda plano)
    assert una.count("<tg-emoji") == una.count("</tg-emoji>")
    assert una.count("emoji-id=") == 5


def test_pe_no_anida_tags_de_pasada_anterior():
    raw = "✅ Actualización completada"
    una = pe(raw)
    assert pe(una) == una
    assert una.count("✅") == 1


def test_pe_convierte_texto_con_html_y_tags_mezclados():
    raw = "<b>🧾 Resumen</b>\n💰 Total: $1.00"
    out = pe(raw)
    assert "<b>" in out and "</b>" in out
    assert f'emoji-id="{EMOJIS["🧾"]}"' in out
    assert f'emoji-id="{EMOJIS["💰"]}"' in out
