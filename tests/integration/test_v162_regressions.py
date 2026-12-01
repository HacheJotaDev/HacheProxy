"""Regresiones v1.6.2 — rediseño limpio de la interfaz.

Lo pedido: fuera la pantalla de términos y condiciones, fuera el soporte
por medio del bot y fuera el tecnicismo «incidente»; una interfaz
profesional, moderna, elegante y fácil de usar.

Verificado aquí:
1. Menú del cliente: 3 acciones; «✉️ Contacto» (URL directa a t.me) SOLO
   cuando hay contacto configurado. SIN pantalla de soporte ni de
   condiciones dentro del bot.
2. Cotización sin mención de condiciones; «✓ Confirmar pedido» directo y
   el pedido conserva su sello interno de versión (auditoría invisible).
3. Ningún texto del cliente contiene «incidente»; sin TERMS/SUPPORT.
4. Panel de administración: la sección se llama «Alertas» (mismo
   funcionamiento: revisión, tickets históricos, obsoletos).
"""

from __future__ import annotations

from app.bot import texts
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client


def _rows(client) -> list[list[str]]:
    markup = (client.screen or {}).get("reply_markup") or {}
    return [[b.get("text") or "" for b in row] for row in markup.get("inline_keyboard", [])]


async def test_menu_limpio_tres_acciones_sin_soporte_ni_condiciones(env, monkeypatch):
    """Menú del cliente: Comprar proxies, Mis proxies, Mis pedidos. Nada de
    Soporte ni Condiciones (v1.6.2); sin contacto configurado no hay botón
    «✉️ Contacto»."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 531)
    await client.start()

    assert _rows(client) == [
        ["🛒 Comprar proxies", "📦 Mis proxies"],
        ["📋 Mis pedidos"],
    ], _rows(client)
    assert not client.has_button("Soporte")
    assert not client.has_button("Condiciones")
    assert not client.has_button("Reportar abuso")
    assert not [b for b in client.buttons() if b.get("url")]

    # El flujo completo sigue operativo tras la limpieza.
    await client.press("Comprar proxies")
    assert "Elige una categoría" in client.text()
    await client.press("Volver al menú")
    await client.press("Mis proxies")
    assert "Aún no tienes proxies" in client.text()
    await client.press("Volver al menú")
    await client.press("Mis pedidos")
    assert "pedidos" in client.text()


async def test_contacto_directo_en_el_menu_cuando_esta_configurado(env, monkeypatch):
    """Con SUPPORT_USERNAME: un único botón «✉️ Contacto» con URL directa
    (t.me) en el menú, en 2 columnas; sin pantallas de soporte dentro del bot."""
    await seed_catalog(env)
    env.settings.support_username = "@contacto_demo"
    client = await make_client(env, monkeypatch, 532)
    await client.start()

    assert _rows(client) == [
        ["🛒 Comprar proxies", "📦 Mis proxies"],
        ["📋 Mis pedidos", "✉️ Contacto"],
    ], _rows(client)
    urls = [b.get("url") for b in client.buttons() if b.get("url")]
    assert urls == ["https://t.me/contacto_demo"], urls

    # /help muestra el mismo menú con el contacto.
    await client.send("/help")
    urls = [b.get("url") for b in client.buttons() if b.get("url")]
    assert urls == ["https://t.me/contacto_demo"], urls


async def test_flujo_de_compra_limpio_sin_condiciones(env, monkeypatch):
    """Compra completa con el flujo limpio: cotización → «Confirmar pedido» →
    factura alojada. Sin mención de condiciones en ninguna pantalla del
    cliente; el pedido conserva su sello interno de versión."""
    from sqlalchemy import select

    from app.db.models import Order

    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 533)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")

    quote = client.text()
    assert "Resumen del pedido" in quote
    assert "condiciones" not in quote.lower()
    assert client.has_button("Confirmar pedido")
    assert not client.has_button("Ver condiciones")

    await client.press("Confirmar pedido")
    assert "Factura de pago" in client.text()
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert pay_now and "Pagar ahora" in pay_now[0]["text"]
    # v1.6.2: la factura ya no lleva botón de soporte.
    assert not client.has_button("Soporte")

    # Sello interno de versión conservado (auditoría, invisible en la UI).
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalars().one()
        assert order.terms_version


async def test_ningun_texto_del_cliente_contiene_incidente():
    """«Incidente» es un tecnicismo interno: no aparece en ningún texto del
    sistema de diseño. Y los módulos eliminados (condiciones/soporte) ya no
    existen en absoluto."""
    for name in dir(texts):
        if name.startswith("_"):
            continue
        value = getattr(texts, name)
        if isinstance(value, str):
            assert "incidente" not in value.lower(), (name, value)
    assert "Algo salió mal" in texts.ERROR_GENERIC
    for eliminado in ("TERMS_TEXT", "TERMS_LABEL", "SUPPORT_MENU",
                      "SUPPORT_UNCONFIGURED", "SUPPORT_ABUSE_LABEL", "SUPPORT_CONTACT_LABEL"):
        assert not hasattr(texts, eliminado), eliminado


async def test_admin_la_seccion_se_llama_alertas(env, monkeypatch):
    """El panel de administración mantiene su funcionamiento (revisión,
    tickets históricos, pedidos obsoletos) bajo el nombre «Alertas» (v1.6.2:
    fuera el tecnicismo «Incidencias»)."""
    from app.services import support as support_service

    await seed_catalog(env)
    async with env.sm() as session:
        from tests.conftest import make_user

        user = await make_user(env, 534)
        await support_service.create_ticket(session, user, "Consulta", "Mensaje.")
        await session.commit()

    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.press("Panel de administración")
    await admin.press("Alertas")
    text = admin.text()
    assert "Alertas" in text
    assert "Incidencias" not in text
    assert "Tickets abiertos · 1" in text
    await admin.press("‹ Panel")
    await admin.press("Volver al menú del cliente")
    assert "Menú principal" in admin.text()
