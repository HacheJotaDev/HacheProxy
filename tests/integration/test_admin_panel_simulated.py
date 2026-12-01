"""Panel de administración recorrido con un admin simulado (v1.1).

Regresiones clave: en 1.0.x «Recargo de producto» y «Suspender cliente» usaban
`state` sin declararlo en la firma (NameError, BUG-101/102) y el AdminFilter
era incompatible con la convención de llamada de aiogram 3 (BUG-125: el panel
entero no respondía). Aquí se pulsa todo el panel a través del dispatcher real.
"""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Product, SupportTicket, User
from app.services import abuse as abuse_service
from app.services import support as support_service
from tests.conftest import make_paid_order, make_user, seed_catalog
from tests.integration.tg_client import make_client

ADMIN_TG = 999  # ADMIN_IDS del fixture del entorno


async def test_panel_principal_y_todas_las_secciones(env, monkeypatch):
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()

    # El menú del admin muestra la entrada del panel
    assert admin.has_button("Panel de administración")
    await admin.send("/admin")

    # v1.8.0: /admin abre el dashboard en lenguaje llano (sin «Dashboard»
    # ni «Ingresos/Bruto/Neto»: Dinero · Tienda · Por atender).
    assert "Panel de administración" in admin.text()
    assert "Ganancia de hoy" in admin.text()
    assert "Saldo del proveedor" in admin.text()

    # v1.8.0: la lista de productos es UN botón por producto; la FICHA
    # concentra costo, precio, ganancia y las dos acciones posibles.
    await admin.press("Productos y precios")
    assert "Toca un producto" in admin.text()
    await admin.press("Residencial Lite")
    assert "Tu costo" in admin.text()
    assert "Ganancia por unidad" in admin.text()
    await admin.press("Pausar venta")
    assert "Pausado" in admin.text()
    await admin.press("Activar venta")
    assert "En venta" in admin.text()
    await admin.press("‹ Productos")
    await admin.press("Precio automático")
    assert "Recargo global" in admin.text()
    await admin.press("Incluir comisiones")
    assert "Recargo global" in admin.text()

    # v1.6.5: Exportar, Mantenimiento y Auditoría desaparecieron del panel;
    # v1.8.0: «Credenciales» también (los diagnósticos del pre-vuelo).
    await admin.press("‹ Productos")
    await admin.press("‹ Panel")
    assert not admin.has_button("Mantenimiento")
    assert not admin.has_button("Exportar")
    assert not admin.has_button("Auditoría")
    assert not admin.has_button("🧮 Precios")
    assert not admin.has_button("Credenciales")
    assert admin.has_button("ventas")  # «▶ Activar ventas» / «⏸ Pausar ventas»

    # El REGISTRO de auditoría se sigue escribiendo (el pausar/activar de
    # la ficha también queda auditado).
    from app.services import audit as audit_service

    async with env.sm() as session:
        entries = await audit_service.tail(session, limit=50)
        actions = {e.action for e in entries}
        assert "product.enabled" in actions

    # Salida al menú de cliente
    await admin.press("Volver al menú del cliente")
    assert "Menú principal" in admin.text()


async def test_admin_ajusta_precios_y_recargo_global(env, monkeypatch):
    """v1.7.0: el precio automático se ajusta TODO con botones (steppers y
    presets); cada toque guarda al instante y queda en audit_logs."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    await admin.press("Productos y precios")
    await admin.press("Precio automático")
    await admin.press("Recargo global")
    assert "Valor actual: 100 %" in admin.text()
    # Stepper ➕10% → 110 (guardado al instante, sin enviar texto)
    await admin.press_step("10%", "➕")
    assert "Valor actual: 110 %" in admin.text()

    from app.services.settings_service import SettingsService

    async with env.sm() as session:
        assert str(await SettingsService(session, env.settings).get_markup_percent()) == "110"

    # Preset exacto: fijar 150 % desde los botones del editor
    await admin.press("150 %")
    assert "Valor actual: 150 %" in admin.text()
    async with env.sm() as session:
        assert str(await SettingsService(session, env.settings).get_markup_percent()) == "150"

    # La edición de la comisión también es por botones (stepper fino)
    await admin.press("‹ Productos y precios")   # catálogo
    await admin.press("Precio automático")       # vista del precio automático
    await admin.press("Comisión")                # editor por botones
    await admin.press_step("0.1%", "➕")
    assert "Valor actual: 0.6 %" in admin.text()

    # v1.6.4: las reglas por categoría desaparecieron del panel — el control
    # de precio es recargo global + precio directo por producto (Catálogo).
    await admin.press("‹ Productos y precios")
    await admin.press("Precio automático")
    assert not admin.has_button("Regla por categoría")


async def test_admin_precio_de_venta_directo_por_producto(env, monkeypatch):
    """v1.6.4: el «recargo %» por producto (que NUNCA afectó a los precios:
    el motor solo leía pricing_rules) se sustituye por el precio de venta
    DIRECTO — mi costo visible y mi precio exacto."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    # Primer producto de la lista (Residencial Lite: $0.40/GB verificado)
    async with env.sm() as session:
        first = (await session.execute(select(Product).order_by(Product.id))).scalars().first()
    assert first is not None and first.cost_cents is not None
    cost, unit = first.cost_cents, first.unit

    await admin.press("Productos y precios")
    # v1.8.0: la lista muestra el precio de venta en el botón del producto;
    # el costo y la ganancia viven en la FICHA.
    await admin.press("Residencial Lite")
    assert f"Tu costo: ${cost / 100:.2f}/{unit}" in admin.text()
    assert f"Precio de venta: ${(2 * cost) / 100:.2f}/{unit} (automático)" in admin.text()
    assert f"Ganancia por unidad: ${cost / 100:.2f}" in admin.text()
    await admin.press("Cambiar precio")
    assert f"Tu costo: ${cost / 100:.2f}/{unit}" in admin.text()
    assert f"Precio actual: ${(2 * cost) / 100:.2f}/{unit} (automático: costo + recargo)" in admin.text()
    # v1.7.0: editor por botones — stepper ➕$0.10 → $0.90 exacto
    await admin.press_step("$0.10", "➕")
    assert f"Precio actual: ${cost / 100 * 2 + 0.10:.2f}/{unit} (tu precio)" in admin.text()

    async with env.sm() as session:
        product = (await session.execute(select(Product).order_by(Product.id))).scalars().first()
        assert product.price_override_cents == 90

    # «Automático» vuelve al precio automático (sin texto, un botón)
    await admin.press("Automático")
    async with env.sm() as session:
        product = (await session.execute(select(Product).order_by(Product.id))).scalars().first()
        assert product.price_override_cents is None

    # Y «‹ Volver al producto» regresa a la ficha actualizada
    await admin.press("‹ Volver al producto")
    assert "Ganancia por unidad" in admin.text()


async def test_admin_clientes_suspension_y_reactivacion_regresion_bug102(env, monkeypatch):
    """BUG-102: en 1.0.x «Suspender» lanzaba NameError (state sin declarar)."""
    await seed_catalog(env)
    victim = await make_user(env, 555)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    await admin.press("Clientes")
    assert "555" in admin.text()
    await admin.press("Ver 555")
    assert "Cliente" in admin.text()
    await admin.press("Suspender")
    # v1.7.0: el motivo se elige con BOTONES (sin teclear)
    assert "Elige el motivo" in admin.text()
    await admin.press("Incumplimiento")
    assert admin.answers_with("Cliente suspendido")

    async with env.sm() as session:
        target = await session.get(User, victim.id)
        assert target.status == "suspended"
        assert "Incumplimiento de las condiciones" in target.suspension_reason
    # El usuario fue notificado
    assert any("suspendida" in m for _, m in env.notifier.user_messages)

    # Reactivación desde la ficha (tras suspender, la ficha re-renderizada
    # es la pantalla actual; «‹ Clientes» lleva a la lista)
    await admin.press("‹ Clientes")
    await admin.press("Ver 555")
    await admin.press("Reactivar")
    assert "Reactivado" in (admin.last_answer() or ("", "", False))[1]
    async with env.sm() as session:
        assert (await session.get(User, victim.id)).status == "active"


async def test_admin_incidencias_pedidos_tickets_y_abuso(env, monkeypatch):
    """Incidencias: pedido en revisión, ticket (responder/cerrar) y abuso."""
    await seed_catalog(env)
    user = await make_user(env, 777)
    await make_paid_order(env, user, quantity=5, enable_live=False)  # → review
    async with env.sm() as session:
        await support_service.create_ticket(session, user, "Líneas", "No puedo generar líneas")
        await abuse_service.create_report(
            session, "spam", "Spam masivo desde la red del cliente", subject_user_id=user.id
        )
        await session.commit()

    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Alertas")

    # Un pedido en revisión, un ticket y un reporte de abuso
    assert "Pedidos en revisión: 1" in admin.text()
    assert "Tickets abiertos: 1" in admin.text()
    assert "Reportes de abuso: 1" in admin.text()

    # Detalle del pedido en revisión, con acciones críticas en filas distintas
    await admin.press("Pedido")
    assert "Pedido en revisión" in admin.text()
    rows = (admin.screen or {}).get("reply_markup", {}).get("inline_keyboard", [])

    def row_of(fragment: str) -> int | None:
        return next(
            (i for i, row in enumerate(rows)
             if any(fragment in (b.get("text") or "") for b in row)),
            None,
        )

    assert row_of("Reintentar") is not None
    assert row_of("Reembolsar") is not None
    assert row_of("Reintentar") != row_of("Reembolsar")
    await admin.press("Reintentar")
    assert admin.answers_with("Reintento")
    # v1.7.0: tras reintentar la pantalla ES la lista de Alertas actualizada
    # (antes se quedaba congelada en el detalle del pedido).
    assert "Alertas" in admin.text()

    # Ticket: ver el detalle NO fuerza el modo respuesta (v1.1)
    await admin.press("Ticket #")
    assert "Ticket #" in admin.text()
    assert "Elige una respuesta rápida" not in admin.text()
    await admin.press("Responder")
    # v1.7.0: respuestas rápidas POR BOTONES (sin teclear)
    assert "Elige una respuesta rápida" in admin.text()
    await admin.press("Gracias por tu paciencia")
    assert admin.answers_with("Respuesta enviada")
    assert any("Gracias por tu paciencia" in m for _, m in env.notifier.user_messages)

    # v1.7.0: tras responder, el detalle del ticket se re-renderiza con el
    # estado actualizado (answered); «‹ Alertas» devuelve a la lista.
    assert "Estado: answered" in admin.text()
    await admin.press("‹ Alertas")

    # Abuso: ver y resolver (v1.7.0: resoluciones por botones)
    assert "Reportes de abuso: 1" in admin.text()
    await admin.press("Reporte")
    assert "Reporte de abuso" in admin.text()
    await admin.press("Resolver")
    assert "Elige la resolución" in admin.text()
    await admin.press("Caso revisado")
    assert admin.answers_with("Reporte cerrado")
    async with env.sm() as session:
        report = (await session.execute(select(abuse_service.AbuseReport))).scalar_one()
        assert report.status == "resolved"


async def test_admin_gate_directo_en_el_panel(env, monkeypatch):
    """v1.6.5: el interruptor de aprovisionamiento real vive DIRECTO en el
    dashboard (Mantenimiento salió del panel; el balance/umbral manuales,
    también: los ajusta el sincronizador o el .env)."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    live_before = admin.has_button("Pausar ventas")
    await admin.press("ventas")
    assert admin.answers_with("Ventas " + ("pausadas" if live_before else "activadas"))
    # v1.1.1: reactivar el gate con proveedor/pasarela simulados avisa de que
    # la puerta comercial bloqueará las ventas en producción.
    await admin.press("ventas")
    assert admin.answers_with("Ventas activadas")
    # Se restaura el estado original
    await admin.press("ventas")
    assert admin.answers_with("Ventas " + ("pausadas" if live_before else "activadas"))


async def test_admin_navegacion_corta_entrada_pendiente(env, monkeypatch):
    """Un admin a mitad de un editor que navega: el flujo queda limpio y el
    texto suelto JAMÁS se aplica como ajuste (regresión BUG-108/115)."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    # Abre un editor por botones…
    await admin.press("Productos y precios")
    await admin.press("Residencial Lite")      # ficha
    await admin.press("Cambiar precio")        # editor por botones
    # …pero navega fuera sin cambiar nada
    await admin.press("‹ Volver al producto")
    await admin.press("‹ Productos")
    assert "Productos y precios" in admin.text()

    # El siguiente texto NO se aplica como valor de ajuste
    screen_before = admin.text()
    await admin.send("hola-mundo")
    assert admin.text() == screen_before
    assert "Guardado" not in admin.text()

    # Y el catálogo sigue intacto
    async with env.sm() as session:
        products = list((await session.execute(select(Product))).scalars())
        assert all(p.price_override_cents is None for p in products)


async def test_admin_ve_pedidos_y_clientes_con_datos(env, monkeypatch):
    await seed_catalog(env)
    user = await make_user(env, 808)
    await make_paid_order(env, user, quantity=5, enable_live=True)

    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    assert "1 completado" in admin.text()

    await admin.press("Clientes")
    assert "808" in admin.text()


async def test_cliente_no_ve_el_panel(env, monkeypatch):
    """El cliente autenticado no recibe nada del panel aunque pulse sus botones."""
    await seed_catalog(env)
    await make_user(env, ADMIN_TG)  # existe un admin, pero el cliente es otro
    client = await make_client(env, monkeypatch, 111)
    await client.start()

    before = client.text()
    await client.send("/admin")
    await client.press_data("adm:dash")
    await client.press_data("adm:pricing:edit:global_markup")
    await client.press_data("adm:catalog:toggle:1.0")
    await client.press_data("adm:incidents:ticket:1")
    assert client.text() == before

    from app.services.settings_service import SettingsService

    async with env.sm() as session:
        svc = SettingsService(session, env.settings)
        assert str(await svc.get_markup_percent()) == "100"  # intacto
    async with env.sm() as session:
        assert len(list((await session.execute(select(SupportTicket))).scalars())) == 0
