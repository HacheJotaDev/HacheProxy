"""Regresiones v1.5.0 — rediseño integral de la experiencia de usuario.

Estilo BotUlp (facturas alojadas, menú minimal, soporte directo):
- Factura de pago: mensaje con 📦 Producto / 📊 Cantidad / 💰 Importe y la
  nota «El pago será verificado antes de procesar tu pedido», con la
  distribución de botones exacta: 💳 Pagar ahora / 🔄 Ya pagué | 🔁 Cambiar
  plan / ❌ Cancelar pago / 📞 Soporte / « Volver al menú.
- Menú del cliente: SOLO 4 botones; el panel de administración solo existe
  para administradores.
- Soporte directo por Telegram (sin flujo de tickets interno); los tickets
  históricos se conservan en la base de datos y siguen visibles al admin.
- Condiciones completas desde la cotización SIN perder la selección.
- «Cambiar plan»: cancela el pedido pendiente y vuelve al catálogo.
- Sin datos técnicos al cliente (recargos, comisiones, ids del proveedor).
- Toda pantalla tiene salida al menú (rutas per_gb y per_ip completas).

Sin pagos reales: todo contra los simuladores (gate de aprovisionamiento y
controles de abuso intactos).
"""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Order, Product, SupportTicket
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client

# Distribución exacta de la factura (estilo BotUlp).
FACTURA_BUTTONS_HOSTED = [
    ["💳 Pagar ahora"],
    ["🔄 Ya pagué", "🔁 Cambiar plan"],
    ["❌ Cancelar pago"],
    ["📞 Soporte"],
    ["« Volver al menú"],
]
FACTURA_BUTTONS_DIRECT = FACTURA_BUTTONS_HOSTED[1:]


def _button_rows(client) -> list[list[str]]:
    """Filas de botones de la pantalla actual como listas de etiquetas."""
    markup = (client.screen or {}).get("reply_markup") or {}
    return [[b.get("text") or "" for b in row] for row in markup.get("inline_keyboard", [])]


async def _walk_to_quote(client, *, qty: int = 5):
    """Camino común: menú → categoría → producto → cantidad → cotización."""
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    for _ in range(qty - 1):
        await client.press("+")
    await client.press("Cotizar")


# ------------------------------------------------------------------ factura


async def test_factura_hospedada_estilo_botulp(env, monkeypatch):
    """Mensaje y distribución de botones de la factura alojada (captura)."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 311)
    await client.start()
    await _walk_to_quote(client)
    await client.press("Acepto")

    text = client.text()
    # Estructura del mensaje según la captura de referencia.
    assert text.startswith("💳 Factura de pago")
    assert "📦 Producto: Residencial Lite (demo)" in text
    assert "📊 Cantidad: 5 GB" in text
    assert "💰 Importe: $4.00 USD" in text
    assert "El pago será verificado antes de procesar tu pedido." in text
    # El nombre comercial, nunca el id técnico del proveedor.
    assert "residential-lite" not in text
    # Referencia del pedido al pie, discreta.
    assert "Pedido HJ-" in text

    # Distribución exacta de botones.
    rows = _button_rows(client)
    assert rows == FACTURA_BUTTONS_HOSTED, rows
    # «Pagar ahora» abre la página de la factura alojada.
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]


async def test_factura_alojada_tambien_sin_dominio_publico(env, monkeypatch):
    """v1.6.0: sin PUBLIC_BASE_URL la factura sigue siendo ALOJADA, con el
    mismo mensaje y la misma distribución de botones — incluido «💳 Pagar
    ahora» con el enlace individual. Sin direcciones de wallet ni
    instrucciones de transferencia dentro de Telegram."""
    await seed_catalog(env)
    env.settings.public_base_url = ""

    client = await make_client(env, monkeypatch, 312)
    await client.start()
    await _walk_to_quote(client)
    await client.press("Acepto")

    text = client.text()
    assert text.startswith("💳 Factura de pago")
    assert "📦 Producto: Residencial Lite (demo)" in text
    assert "📊 Cantidad: 5 GB" in text
    assert "💰 Importe: $4.00 USD" in text
    assert "El pago será verificado antes de procesar tu pedido." in text
    # Ni direcciones de wallet ni instrucciones de transferencia.
    assert "Dirección de pago" not in text
    assert "Envía exactamente" not in text
    # Misma distribución de botones que la factura con dominio público.
    rows = _button_rows(client)
    assert rows == FACTURA_BUTTONS_HOSTED, rows
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert len(pay_now) == 1 and "Pagar ahora" in pay_now[0]["text"]


async def test_cambiar_plan_cancela_el_pendiente_y_vuelve(env, monkeypatch):
    """«🔁 Cambiar plan» cancela el pedido sin cobro y vuelve al catálogo."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 313)
    await client.start()
    await _walk_to_quote(client)
    await client.press("Acepto")
    assert "Factura de pago" in client.text()

    await client.press("Cambiar plan")
    # Vuelve a la selección de categoría: puede elegir otro plan.
    assert "Elige una categoría" in client.text()

    # El pedido pendiente quedó cancelado en la base de datos (sin cobro).
    async with env.sm() as session:
        orders = list((await session.execute(select(Order))).scalars())
        assert len(orders) == 1 and orders[0].status == "cancelled"

    # Y el flujo sigue operativo: se puede comprar de inmediato.
    await client.press("Residencial")
    await client.press("Residencial Lite")
    assert client.has_button("Elegir cantidad")


async def test_ya_pague_verifica_y_cancelar_pago_cierra(env, monkeypatch):
    """«Ya pagué» consulta la pasarela; «Cancelar pago» cierra sin cobro."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 314)
    await client.start()
    await _walk_to_quote(client)
    await client.press("Acepto")
    await client.press("Ya pagué")
    assert "Esperando pago" in client.text()
    await client.press("Cancelar pago")
    assert "Pedido cancelado" in client.text()
    assert "No se ha cobrado nada" in client.text()
    async with env.sm() as session:
        orders = list((await session.execute(select(Order))).scalars())
        assert orders[0].status == "cancelled"


# ------------------------------------------------------------- menú y admin


async def test_menu_cliente_exacto_y_panel_solo_para_admins(env, monkeypatch):
    """El menú del cliente tiene SOLO 4 botones; el panel es solo de admins."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 315)
    await client.start()
    assert _button_rows(client) == [
        ["🛒 Comprar proxies", "📦 Mis proxies"],
        ["📋 Mis pedidos", "📞 Soporte"],
    ]
    assert not client.has_button("Panel de administración")
    assert not client.has_button("Mi cuenta")
    assert not client.has_button("Pagos y facturas")
    assert not client.has_button("Guía")
    assert not client.has_button("Términos")

    # Un callback de admin fabricado por un cliente NO abre el panel.
    before = client.text()
    await client.press_data("adm:dash")
    assert client.text() == before
    await client.press("Mis pedidos")
    assert "pedidos" in client.text()  # el bot sigue vivo

    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    assert admin.has_button("Panel de administración")
    await admin.press("Panel de administración")
    assert "Dashboard" in admin.text()
    await admin.press("Volver al menú del cliente")
    assert _button_rows(admin) == [
        ["🛒 Comprar proxies", "📦 Mis proxies"],
        ["📋 Mis pedidos", "📞 Soporte"],
        ["🛠 Panel de administración"],
    ]


async def test_callbacks_obsoletos_no_rompen_el_bot(env, monkeypatch):
    """Botones de versiones anteriores (guía, cuenta, facturas): sin crash."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 316)
    await client.start()
    for data in ("menu:guide", "menu:account", "menu:payments", "menu:new_ticket"):
        await client.press_data(data)
    # El bot sigue operativo tras los callbacks huérfanos.
    await client.press("Comprar proxies")
    assert "Elige una categoría" in client.text()


# ----------------------------------------------------------------- soporte


async def test_soporte_directo_canal_unico(env, monkeypatch):
    """Contacto oficial + abuso/reclamaciones + condiciones; sin tickets."""
    await seed_catalog(env)
    env.settings.support_username = "hachesoporte"
    client = await make_client(env, monkeypatch, 317)
    await client.start()
    await client.press("Soporte")

    assert "Escríbenos directamente" in client.text()
    assert "@hachesoporte" in client.text()
    urls = [b.get("url") for b in client.buttons() if b.get("url")]
    assert urls == ["https://t.me/hachesoporte", "https://t.me/hachesoporte"], urls
    labels = [t for row in _button_rows(client) for t in row]
    assert "📞 Contactar soporte" in labels
    assert "🚩 Reportar abuso o reclamación" in labels
    # SIN flujo de tickets interno: no existe botón que abra uno.
    assert "Abrir un ticket" not in labels
    # Y ningún texto pide al cliente crear uno.
    assert "ticket" not in client.text().lower()


async def test_tickets_historicos_conservados_y_visibles_al_admin(env, monkeypatch):
    """Los tickets históricos siguen en la BD y en Incidencias (admin)."""
    from app.services import support as support_service

    await seed_catalog(env)
    async with env.sm() as session:
        from tests.conftest import make_user

        user = await make_user(env, 318)
        ticket = await support_service.create_ticket(
            session, user, "Consulta histórica", "Mensaje del ticket antiguo."
        )
        await session.commit()
        assert ticket.id > 0

    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.press("Panel de administración")
    await admin.press("Incidencias")
    assert "Tickets abiertos · 1" in admin.text()
    await admin.press("Ticket #")
    assert "Consulta histórica" in admin.text()
    # La tabla sigue existiendo (conservación histórica, sin migraciones).
    async with env.sm() as session:
        assert len(list((await session.execute(select(SupportTicket))).scalars())) == 1


# ------------------------------------------------------- condiciones y FSM


async def test_condiciones_desde_la_cotizacion_no_pierden_la_compra(env, monkeypatch):
    """«Ver condiciones» no limpia la FSM: «Acepto» sigue siendo válido."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 319)
    await client.start()
    await _walk_to_quote(client)
    assert "Resumen del pedido" in client.text()

    async with env.sm() as session:
        product = (
            await session.execute(
                select(Product).where(Product.provider_product_id == "residential-lite")
            )
        ).scalar_one()
        pid = product.id

    await client.press("Ver condiciones")
    assert "Condiciones de uso" in client.text()
    assert "versión" in client.text()
    # Salida desde la pantalla de condiciones.
    assert client.has_button("Volver al menú")

    # El cliente vuelve a pulsar «Acepto» en el mensaje anterior de la
    # cotización (comportamiento real de Telegram): la selección sobrevive.
    await client.press_data(f"conf:accept:{pid}")
    assert "Factura de pago" in client.text()


# ------------------------------------------------------------- navegación


async def test_navegacion_completa_con_salida_ruta_per_gb(env, monkeypatch):
    """Ruta por GB: todas las pantallas responden y tienen salida al menú."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 320)
    await client.start()

    pasos = [
        ("Comprar proxies", "Elige una categoría"),
        ("Residencial", "Elige un producto"),
        ("Residencial Lite", "Residencial Lite"),
        ("Elegir cantidad", "Cantidad"),
        ("Cotizar", "Resumen del pedido"),
        ("Ver condiciones", "Condiciones de uso"),
    ]
    for boton, fragmento in pasos:
        await client.press(boton)
        assert fragmento in client.text(), (boton, fragmento, client.text()[:200])
        # Toda pantalla tiene salida: cancelación o retorno al menú.
        assert client.has_button("Volver al menú") or client.has_button("Cancelar"), (
            boton,
            [t for row in _button_rows(client) for t in row],
        )
    await client.press("Volver al menú")
    assert "Menú principal" in client.text()


async def test_navegacion_completa_con_salida_ruta_per_ip(env, monkeypatch):
    """Ruta por IP (país → periodo → cantidad): sin pantallas sin salida."""
    await seed_catalog(env, product_id="isp-dedicated")
    async with env.sm() as session:
        from app.db.models import Product as P

        isp = (
            await session.execute(select(P).where(P.provider_product_id == "isp-dedicated"))
        ).scalar_one()
        isp.enabled = True
        await session.commit()

    client = await make_client(env, monkeypatch, 321)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("ISP")
    await client.press("ISP dedicado")
    assert client.has_button("Elegir país y periodo")
    await client.press("Elegir país y periodo")
    # Pantalla de países: cancelación y salida al menú.
    assert client.has_button("Cancelar compra")
    assert client.has_button("Volver al menú")
    await client.press("USA")
    # Pantalla de periodos: v1.5.0 también con salida al menú.
    assert client.has_button("Volver al menú")
    await client.press("30 días")
    assert "Cantidad" in client.text()
    await client.press("+")
    await client.press("Cotizar")
    assert "Resumen del pedido" in client.text()
    assert "🌍 País: USA" in client.text()
    assert "🗓 Periodo: 30 días" in client.text()
    await client.press("Acepto")
    assert "Factura de pago" in client.text()
    assert "🌍 País: USA" in client.text()


# ------------------------------------------------- limpieza de la interfaz


async def test_help_breve_sin_manual(env, monkeypatch):
    """/help muestra la misma bienvenida breve del arranque: sin manual."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 322)
    await client.start()
    start_text = client.text()
    await client.send("/help")
    assert client.text() == start_text
    # Breve y comercial: tres líneas de contenido, sin manual de uso.
    assert len(start_text) < 320
    assert "Guía" not in start_text
    assert _button_rows(client) == [
        ["🛒 Comprar proxies", "📦 Mis proxies"],
        ["📋 Mis pedidos", "📞 Soporte"],
    ]


async def test_cotizacion_y_factura_sin_datos_tecnicos(env, monkeypatch):
    """Ni recargos, ni comisiones, ni ids del proveedor en pantallas cliente."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 323)
    await client.start()
    await _walk_to_quote(client)
    quote = client.text()
    assert "Resumen del pedido" in quote
    for palabra in ("Recargo", "Comisión", "pasarela", "proveedor", "residential-lite"):
        assert palabra not in quote, palabra
    await client.press("Acepto")
    factura = client.text()
    assert "Factura de pago" in factura
    for palabra in ("Recargo", "Comisión", "residential-lite", "markup", "yourCost"):
        assert palabra not in factura, palabra
