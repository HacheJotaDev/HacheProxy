"""Regresiones v1.6.3 — estilo «caja» y panel admin a un clic.

Lo pedido: usar el diseño de ejemplo (saludo + tarjetas ╭───✦/├─/╰───✦ +
separador ┈ + pie de contacto) mejorándolo, y un panel de administración
más fácil de usar sin cosas innecesarias.

Verificado aquí:
1. /admin abre DIRECTO el dashboard (la pantalla-título duplicada desapareció)
   con todas las secciones a un clic.
2. «Alertas» lleva el número de pendientes cuando los hay (badge).
3. Bienvenida personal: saludo por nombre, tarjeta de ventajas y pie
   «⭐️ Contacto» solo con contacto configurado.
4. Mantenimiento ya no duplica el botón de sincronizar del Catálogo.
"""

from __future__ import annotations

from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client


def _rows(client) -> list[list[str]]:
    markup = (client.screen or {}).get("reply_markup") or {}
    return [[b.get("text") or "" for b in row] for row in markup.get("inline_keyboard", [])]


async def test_admin_abre_directo_el_dashboard(env, monkeypatch):
    """v1.6.3: /admin ES el dashboard (datos + secciones a un clic); la
    pantalla-título que solo repetía los nombres de los botones desapareció."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")

    # Sin pantalla-título intermedia: datos desde el primer mensaje.
    # (v1.8.0: el dashboard va en lenguaje llano — Dinero · Tienda · Por atender)
    assert "Panel de administración" in admin.text()
    assert "Ganancia de hoy" in admin.text()
    # Estilo caja: tarjetas con marco.
    assert "╭───✦" in admin.raw_text()
    assert "╰───✦" in admin.raw_text()
    assert "Dinero" in admin.text()
    assert "Por atender" in admin.text()

    # v1.6.5: panel limpio — tres secciones a un clic.
    for seccion in ("Alertas", "Productos y precios", "Clientes"):
        assert admin.has_button(seccion), seccion
    # Lo innecesario desapareció; lo esencial vive directo en el dashboard.
    for fuera in ("🧮 Precios", "🗂 Catálogo", "Mantenimiento", "Exportar", "Auditoría", "Credenciales"):
        assert not admin.has_button(fuera), fuera
    assert admin.has_button("ventas")  # «▶ Activar ventas» / «⏸ Pausar ventas"

    # Y el panel sigue siendo exclusivo de admins.
    client = await make_client(env, monkeypatch, 111)
    await client.start()
    assert not client.has_button("Alertas")
    assert not client.has_button("Mantenimiento")
    assert not client.has_button("ventas")


async def test_alertas_lleva_el_numero_de_pendientes(env, monkeypatch):
    """v1.6.3: el botón «Alertas» muestra el número de pendientes (badge);
    sin pendientes no lleva número."""
    from app.services import support as support_service

    await seed_catalog(env)
    async with env.sm() as session:
        from tests.conftest import make_user

        user = await make_user(env, 541)
        await support_service.create_ticket(session, user, "Duda", "Mensaje del ticket.")
        await session.commit()

    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.press("Panel de administración")
    assert admin.has_button("Alertas · 1")

    # El badge lleva a la tarjeta-resumen con el contador visible.
    await admin.press("Alertas · 1")
    assert "Tickets abiertos: 1" in admin.text()
    assert "Todo en orden" not in admin.text()

    # Sin pendientes el botón vuelve a su forma simple.
    from sqlalchemy import select

    from app.db.models import SupportTicket

    await admin.press("‹ Panel")
    async with env.sm() as session:
        ticket = (await session.execute(select(SupportTicket))).scalar_one()
        await support_service.close_ticket(session, ticket.id, 999)
        await session.commit()
    # Sin pendientes el botón vuelve a su forma simple (recarga del panel).
    await admin.send("/admin")
    assert admin.has_button("Alertas")
    assert not admin.has_button("Alertas ·")


async def test_bienvenida_personal_con_estilo_caja(env, monkeypatch):
    """v1.6.3: saludo por nombre + tarjeta de ventajas + CTA; /help repite la
    misma pantalla; el pie «⭐️ Contacto» solo con contacto configurado."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 542)
    await client.start()

    assert "👋 Hola, Cliente" in client.text()
    assert "HacheProxy" in client.text()
    assert "╭───✦" in client.raw_text()
    assert "┈┈┈┈┈┈┈┈┈" in client.raw_text()
    for ventaja in ("alto rendimiento", "criptomonedas", "Entrega automática"):
        assert ventaja in client.text(), ventaja
    # Sin contacto configurado: sin pie ⭐️.
    assert "⭐️ Contacto" not in client.text()

    # /help muestra exactamente la misma pantalla.
    await client.send("/help")
    assert "👋 Hola, Cliente" in client.text()

    # Con contacto configurado aparece el pie (además del botón del menú).
    env.settings.support_username = "contacto_demo"
    client2 = await make_client(env, monkeypatch, 543)
    await client2.start()
    assert "⭐️ Contacto: @contacto_demo" in client2.text()


async def test_sincronizar_y_modo_en_sitio_unico(env, monkeypatch):
    """v1.6.5: Mantenimiento salió del panel; la sincronización vive SOLO en
    «Productos y precios» y el modo del proveedor (SIMULADO/comercial) se
    ve en el dashboard."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.press("Panel de administración")
    assert "Panel de administración" in admin.text()
    assert "modo DEMO" in admin.text()   # proveedor simulado, en llano
    assert not admin.has_button("Mantenimiento")

    await admin.press("Productos y precios")
    assert admin.has_button("Sincronizar")
    assert admin.has_button("Precio automático")
