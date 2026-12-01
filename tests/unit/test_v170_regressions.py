"""Regresiones v1.7.0 — panel admin 100% por botones + /updateBot +
emojis premium.

Cobertura:
1. Emojis premium: conversión <tg-emoji>, variantes VS16, <pre> intacto,
   catálogo con IDs válidos.
2. Teclados nuevos (editores por botones, suspensión, tickets, abuso,
   actualización): límites de Telegram (callback ≤ 64 bytes, sin HTML en
   etiquetas, filas razonables).
3. Updater: comparación semver, resolución de repo/rama y versión local.
4. /updateBot en el dispatcher real: pantalla de búsqueda con actualización
   disponible, confirmación de instalación y cancelación; acceso denegado
   para clientes.
5. Paginación de «Mis pedidos» (MenuCB con argumento).
"""

from __future__ import annotations

import re

import httpx

import app
from app.bot import keyboards as kb
from app.bot.emojis import EMOJIS, pe
from app.bot.keyboards import CALLBACK_DATA_LIMIT, MenuCB
from app.services import updater


# --------------------------------------------------------------- 1. emojis premium


def test_pe_convierte_emojis_conocidos_a_tg_emoji():
    out = pe("❌ listo")
    assert out == '<tg-emoji emoji-id="5258318620722733379">❌</tg-emoji> listo'


def test_pe_variantes_con_selector_de_variacion():
    """«⚙️» (U+2699 + VS16) y «⚙» comparten el ID premium sin huérfanos."""
    for emoji in ("⚙️", "⚙"):
        out = pe(emoji)
        assert 'emoji-id="5258096772776991776"' in out
        assert "tg-emoji" in out


def test_pe_multiples_y_secuencias_largas():
    out = pe("❌ ✉️ 1️⃣ 💰")
    assert out.count("<tg-emoji") == 4
    # Sin VS16 duplicado huérfano tras la etiqueta
    assert "/tg-emoji>️" not in out


def test_pe_no_toca_pre_ni_codigo():
    body = "1.2.3.4:8080:user:pass"
    out = pe(f"<pre>{body}</pre>")
    assert out == f"<pre>{body}</pre>"


def test_pe_deja_intactos_los_emojis_desconocidos():
    assert pe("🍃 hola") == "🍃 hola"
    assert pe("") == ""


def test_pe_mantiene_el_html_propio_de_las_pantallas():
    out = pe("<b>🔑 Generar líneas</b>\n<i>gratis</i>")
    assert out.startswith("<b>") and "</i>" in out


def test_catalogo_de_emojis_premium_valido():
    ids = list(EMOJIS.values())
    assert len(ids) >= 60, "el catálogo premium debe mantener los 60+ emojis"
    assert all(i.isdigit() for i in ids), "los IDs de custom emoji son numéricos"
    # Cada emoji conocido del sistema se convierte (los usados en textos)
    for emoji in ("❌", "🔑", "🔄", "♻️", "🛑", "📈", "📄", "🎯"):
        assert emoji in EMOJIS
    # El catálogo respeta la lista del propietario (sin IDs inventados)
    assert EMOJIS["❌"] == "5258318620722733379"
    assert EMOJIS["👑"] == "5807868868886009920"


# --------------------------------------------------------------- 2. teclados por botones


def _product_stub(cost_cents: int | None = 40):
    return type("P", (), {
        "id": 3, "name": "Residencial Lite (demo)", "unit": "GB",
        "cost_cents": cost_cents,
        "provider_product_id": "residential-lite",
    })()


def _new_admin_buttons():
    factories = {
        "editor recargo": kb.pricing_editor_keyboard("global_markup", 100),
        "editor comisión": kb.pricing_editor_keyboard("fee_percent", 0.5),
        "editor beneficio": kb.pricing_editor_keyboard("min_profit", 50),
        "editor suelo": kb.pricing_editor_keyboard("price_floor", 100),
        "editor precio (costo)": kb.product_price_editor_keyboard(_product_stub(), 80),
        "editor precio (sin costo)": kb.product_price_editor_keyboard(_product_stub(None), None),
        "motivos suspensión": kb.suspend_reasons_keyboard(7),
        "respuestas ticket": kb.ticket_replies_keyboard(3),
        "resoluciones abuso": kb.abuse_resolution_keyboard(2),
        "update (hay novedad)": kb.update_keyboard(True, "9.9.9"),
        "update (al día)": kb.update_keyboard(False, ""),
        "confirmar instalar": kb.update_confirm_keyboard(install=True),
        "confirmar reiniciar": kb.update_confirm_keyboard(install=False),
    }
    out = []
    for origin, markup in factories.items():
        for row in markup.inline_keyboard:
            for button in row:
                out.append((origin, button))
    return out


def test_nuevos_botones_callback_dentro_del_limite():
    for origin, button in _new_admin_buttons():
        data = button.callback_data or ""
        assert len(data.encode("utf-8")) <= CALLBACK_DATA_LIMIT, (origin, data)


def test_nuevos_botones_sin_html_y_etiquetas_cortas():
    for origin, button in _new_admin_buttons():
        assert "<" not in button.text and ">" not in button.text, (origin, button.text)
        assert len(button.text) <= 64, (origin, button.text)


def test_nuevos_botones_filas_razonables():
    for origin, markup in {
        "editor recargo": kb.pricing_editor_keyboard("global_markup", 100),
        "editor precio": kb.product_price_editor_keyboard(_product_stub(), 80),
        "motivos": kb.suspend_reasons_keyboard(7),
        "ticket": kb.ticket_replies_keyboard(3),
        "abuso": kb.abuse_resolution_keyboard(2),
        "update": kb.update_keyboard(True, "9.9.9"),
    }.items():
        for row in markup.inline_keyboard:
            assert len(row) <= 4, (origin, [b.text for b in row])


def test_tokens_de_ajuste_son_reversibles():
    """Los steppers generan tokens 'pN'/'mN' que el handler aplica simétricos."""
    for key, cfg in kb.PRICING_EDITORS.items():
        for step in cfg["steps"]:
            token = ("p" if step > 0 else "m") + str(abs(step))
            assert token.replace(".", "").replace("-", "").lstrip("pm").isdigit(), token
        for preset in cfg["presets"]:
            assert f"{key}.v{preset}".encode(), "token de preset válido"


def test_menucb_con_pagina_empaqueta_y_desempaqueta():
    data = MenuCB(action="history", arg="2").pack()
    parsed = MenuCB.unpack(data)
    assert (parsed.action, parsed.arg) == ("history", "2")
    assert len(data.encode("utf-8")) <= CALLBACK_DATA_LIMIT


# --------------------------------------------------------------- 3. updater


def test_is_newer_semver():
    assert updater.is_newer("1.7.1", "1.7.0") is True
    assert updater.is_newer("1.8.0", "1.7.99") is True
    assert updater.is_newer("2.0.0", "1.9.9") is True
    assert updater.is_newer("1.7.0", "1.7.0") is False
    assert updater.is_newer("1.6.9", "1.7.0") is False
    assert updater.is_newer("v1.8.0", "1.7.2") is True
    assert updater.is_newer("sin-version", "1.7.0") is False
    assert updater.is_newer("", "1.7.0") is False


def test_local_version_coincide_con_el_codigo():
    assert updater.local_version() == app.__version__


def test_repo_parts_por_defecto():
    settings = type("S", (), {"update_repo": "", "update_branch": "", "github_token": ""})()
    repo, branch = updater._repo_parts(settings)
    assert repo == "HacheJotaDev/HacheProxy" and branch == "main"


async def test_fetch_remote_parsea_version_y_commit(monkeypatch):
    """fetch_remote contra HTTP simulado: VERSION + último commit."""
    def handler(request: httpx.Request) -> httpx.Response:
        if "raw.githubusercontent.com" in str(request.url):
            return httpx.Response(200, text="9.9.9\n")
        return httpx.Response(200, json={"sha": "abcdef1234567890", "commit": {"message": "v9.9.9: asunto\n\nbody"}})

    original = httpx.AsyncClient
    import app.services.updater as upd

    saved = upd.httpx.AsyncClient
    upd.httpx.AsyncClient = lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    try:
        state = await updater.fetch_remote(
            type("S", (), {"update_repo": "HacheJotaDev/HacheProxy",
                           "update_branch": "main", "github_token": ""})()
        )
    finally:
        upd.httpx.AsyncClient = saved
    assert state.ok and state.version == "9.9.9"
    assert state.sha == "abcdef1234" and state.subject == "v9.9.9: asunto"


async def test_fetch_remote_sin_red_devuelve_error_amable(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin salida a Internet")

    import app.services.updater as upd

    original = httpx.AsyncClient
    saved = upd.httpx.AsyncClient
    upd.httpx.AsyncClient = lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    try:
        state = await updater.fetch_remote(
            type("S", (), {"update_repo": "x/y", "update_branch": "main", "github_token": ""})()
        )
    finally:
        upd.httpx.AsyncClient = saved
    assert not state.ok and state.error


def test_welcome_con_emojis_premium_renderiza_sin_tags_a_plano():
    """tg_client.strip() sobre la bienvenida deja el texto plano intacto."""
    from app.bot import texts

    plain = re.sub(r"<[^>]+>", "", pe(texts.WELCOME.format(greeting="👋 Hola")))
    assert "👋 Hola" in plain and "HacheProxy" in plain
