"""Regresiones v1.6.11 — bot 100% por botones + entrega rotativa/país (contrato oficial).

Fuente de verdad: https://hproxy.com/docs/proxy-api/plans (#generate)
- POST /plans/{id}/generate: TODOS los campos opcionales; sin `country` la
  rotación es GLOBAL y sin `stickyMinutes` la línea es ROTATIVA (la IP cambia
  en cada petición). El cuerpo es estricto: los campos que no aplican se
  OMITEN (nunca se envían como null).
- La generación es gratis y repetible; el tráfico solo se consume al usar las
  líneas.

Cobertura:
1. Cliente HTTP: omite `country`/`stickyMinutes` cuando no aplican.
2. Mock del proveedor: fiel al mismo contrato.
3. Flujo de entrega stateless: todo el contexto viaja en callback_data
   (sin FSM), con el orden Tipo → (País) → Sesión → Cantidad → generar.
4. Rotativa global: sin país, sin stickyMinutes. Por país: country presente.
   IP fija: stickyMinutes presente. IP cambiante: ausente.
5. Cantidad de compra 100% por botones: presets + guía al teclear.
6. Límites de Telegram: callback_data ≤ 64 bytes en todo el flujo de entrega.
"""

from __future__ import annotations

import httpx

from app.bot import keyboards as kb
from app.bot.keyboards import CALLBACK_DATA_LIMIT, DelivCB
from app.integrations.hproxy.client import HProxyClient
from app.integrations.hproxy.mock import MockHProxyClient


# --------------------------------------------------------------- 1. cliente HTTP


def _client_capturing(captured: list[dict]) -> HProxyClient:
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append({
            "path": request.url.path,
            "body": request.read().decode() or "{}",
            "customer": request.headers.get("X-Reseller-Customer-Id"),
        })
        return httpx.Response(200, json={
            "lines": ["1.2.3.4:10000:u:p"],
            "productId": "residential-lite",
        })

    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    import app.integrations.hproxy.client as mod

    saved = mod.httpx.AsyncClient
    mod.httpx.AsyncClient = lambda **kw: original(transport=transport, **kw)
    try:
        return HProxyClient("hp-clave-de-prueba-no-real", "https://hproxy.com/api/v1")
    finally:
        mod.httpx.AsyncClient = saved


async def test_generate_rotativa_global_omite_country_y_sticky():
    """Rotativa global + IP cambiante: cuerpo {'count': N} EXACTO (contrato oficial)."""
    captured: list[dict] = []
    client = _client_capturing(captured)
    try:
        await client.generate_lines("plan_1", count=3)
    finally:
        pass
    assert captured[0]["path"] == "/api/v1/plans/plan_1/generate"
    import json

    body = json.loads(captured[0]["body"])
    assert body == {"count": 3}, body  # sin country, sin stickyMinutes


async def test_generate_pais_con_ip_fija_envia_ambos_campos():
    import json

    captured: list[dict] = []
    client = _client_capturing(captured)
    await client.generate_lines("plan_1", count=5, country="US", sticky_minutes=10)
    body = json.loads(captured[0]["body"])
    assert body == {"count": 5, "country": "US", "stickyMinutes": 10}


async def test_generate_pais_rotativo_solo_country():
    """País + IP cambiante: country presente, stickyMinutes ausente."""
    import json

    captured: list[dict] = []
    client = _client_capturing(captured)
    await client.generate_lines("plan_1", count=2, country="DE", sticky_minutes=None)
    body = json.loads(captured[0]["body"])
    assert body == {"count": 2, "country": "DE"}


async def test_generate_ip_fija_sin_pais_solo_sticky():
    import json

    captured: list[dict] = []
    client = _client_capturing(captured)
    await client.generate_lines("plan_1", count=1, country=None, sticky_minutes=10)
    body = json.loads(captured[0]["body"])
    assert body == {"count": 1, "stickyMinutes": 10}


async def test_generate_envia_contexto_de_cliente_reseller():
    captured: list[dict] = []
    client = _client_capturing(captured)
    await client.generate_lines("plan_1", count=1, reseller_customer_id="tg-42")
    assert captured[0]["customer"] == "tg-42"


# --------------------------------------------------------------- 2. mock fiel


async def test_mock_generate_sin_country_es_global():
    mock = MockHProxyClient(initial_balance_cents=1_000)
    mock._plans["plan_x"] = {"id": "plan_x"}
    out = await mock.generate_lines("plan_x", count=2)
    assert out["country"] is None and out["stickyMinutes"] is None
    assert all("global" in line for line in out["lines"])


async def test_mock_generate_con_pais_y_sticky():
    mock = MockHProxyClient(initial_balance_cents=1_000)
    mock._plans["plan_x"] = {"id": "plan_x"}
    out = await mock.generate_lines("plan_x", count=2, country="BR", sticky_minutes=10)
    assert out["country"] == "BR" and out["stickyMinutes"] == 10
    assert all("br" in line for line in out["lines"])


# --------------------------------------------------------------- 3. flujo stateless


def test_deliv_callback_data_dentro_del_limite():
    """Todo callback del flujo de entrega ≤ 64 bytes (límite de Telegram)."""
    longest = 0
    for oid in (1, 99_999):
        markups = [
            kb.delivery_entry_keyboard(oid),
            kb.generate_country_keyboard(oid),
            kb.delivery_sticky_keyboard(oid, "rot"),
            kb.delivery_sticky_keyboard(oid, "country", "US"),
            kb.delivery_count_keyboard(oid, "rot"),
            kb.delivery_count_keyboard(oid, "country", "US", "fix"),
            kb.delivery_keyboard(oid, True),
        ]
        for markup in markups:
            for row in markup.inline_keyboard:
                for b in row:
                    data = b.callback_data or ""
                    longest = max(longest, len(data.encode("utf-8")))
                    assert len(data.encode("utf-8")) <= CALLBACK_DATA_LIMIT, data
    assert longest > 0


def test_deliv_ctx_posicional_con_pais_vacio():
    """El país vacío deja segmento vacío: \"rot..rot\" se parsea sin desplazamientos."""
    ctx = kb._deliv_ctx("rot")
    assert ctx == "rot.."
    data = DelivCB(action="count", order_id=7, arg=f"{ctx}rot.3").pack()
    parsed = DelivCB.unpack(data)
    assert (parsed.action, parsed.order_id, parsed.arg) == ("count", 7, "rot..rot.3")


def test_cadena_completa_del_flujo_por_callbacks():
    """entry → mode → country → sticky → count: los callbacks encadenan sin FSM."""
    oid = 42
    # Paso 1: rotativa global
    b = kb.delivery_entry_keyboard(oid).inline_keyboard[0][0]
    cb = DelivCB.unpack(b.callback_data)
    assert cb.action == "mode" and cb.arg == "rot"
    # Paso 2: IP fija → ctx "rot..fix"
    b = kb.delivery_sticky_keyboard(oid, "rot").inline_keyboard[1][0]
    cb = DelivCB.unpack(b.callback_data)
    assert cb.arg == "rot..fix"
    # Paso 3 (variante país): US → IP cambiante → 5 líneas
    b = kb.generate_country_keyboard(oid).inline_keyboard[0][0]
    cb = DelivCB.unpack(b.callback_data)
    assert cb.action == "country" and cb.arg == "country.US"
    b = kb.delivery_sticky_keyboard(oid, "country", "US").inline_keyboard[0][0]
    cb = DelivCB.unpack(b.callback_data)
    assert cb.arg == "country.US.rot"
    b = kb.delivery_count_keyboard(oid, "country", "US", "rot").inline_keyboard[0][3]
    cb = DelivCB.unpack(b.callback_data)
    assert cb.action == "count" and cb.arg == "country.US.rot.5"


def test_presets_de_cantidad_acotados_al_producto():
    """GB: 1/5/10/25/50/100; per-IP: 1/2/5/10/25; el mínimo siempre presente."""
    assert kb.quantity_presets("GB", 1, 10000) == [1, 5, 10, 25, 50, 100]
    assert kb.quantity_presets("IP", 1, 10000) == [1, 2, 5, 10, 25]
    # Producto con máximo 8 GB: solo caben 1 y 5
    assert kb.quantity_presets("GB", 1, 8) == [1, 5]
    # Mínimo por encima de los presets: aparece el mínimo
    assert kb.quantity_presets("GB", 250, None) == [250]
    markup = kb.quantity_keyboard(3, 1, 1, 8, "GB")
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "1 GB" in labels and "5 GB" in labels and "100 GB" not in labels


# --------------------------------------------------------------- 4. entrega textual


def test_fmt_lines_rotativa_y_pais():
    from app.bot.utils import fmt_lines

    out_rot = fmt_lines(["h:p:u:pass"], "rotativa", "IP cambiante")
    assert "rotativa global" in out_rot and "IP cambiante" in out_rot
    assert "h:p:u:pass" in out_rot
    out_us = fmt_lines(["h:p:u:pass"], "US", "IP fija")
    assert "US" in out_us and "IP fija" in out_us
    vacio = fmt_lines([], "US", "IP fija")
    assert "No se generaron líneas" in vacio
