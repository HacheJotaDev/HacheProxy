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

    # v1.6.3: /admin abre directamente el dashboard (sin pantalla-título)
    assert "Dashboard" in admin.text()
    assert "Ingresos" in admin.text()
    assert "Saldo proveedor" in admin.text()

    # Precios: vista y alternancia de comisiones (todas las secciones a un clic)
    await admin.press("Precios")
    assert "Recargo global" in admin.text()
    await admin.press("Incluir comisiones")
    assert "Recargo global" in admin.text()

    # Catálogo: vista + alternar un producto
    await admin.press("Panel")
    await admin.press("Catálogo")
    assert "Catálogo" in admin.text()
    await admin.press("Deshabilitar")
    assert "❌" in admin.text()
    await admin.press("Habilitar")
    assert "✅" in admin.text()

    # Mantenimiento: vista completa
    await admin.press("Panel")
    await admin.press("Mantenimiento")
    assert "Mantenimiento" in admin.text()
    assert "LIVE_ORDERS" in admin.text()

    # Exportar: las 4 exportaciones envían documentos
    await admin.press("Panel")
    await admin.press("Exportar")
    assert "Exportar" in admin.text()
    await admin.press("Pedidos 7")
    await admin.press("Pedidos 30")
    await admin.press("Libro contable")
    await admin.press("Pagos 30")
    assert admin.session.names().count("SendDocument") == 4

    # Auditoría: entradas registradas de las acciones anteriores
    await admin.press("Panel")
    await admin.press("Auditoría")
    assert "Auditoría" in admin.text()
    assert "product.enabled" in admin.text()
    await admin.press("Panel")

    # Salida al menú de cliente
    await admin.press("Volver al menú del cliente")
    assert "Menú principal" in admin.text()


async def test_admin_ajusta_precios_y_recargo_global(env, monkeypatch):
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    await admin.press("Precios")
    await admin.press("Recargo global")
    assert "recargo global" in admin.text().lower()
    await admin.send("150")
    assert "Valor actualizado" in admin.text()
    assert admin.has_button("Volver al panel")

    from app.services.settings_service import SettingsService

    async with env.sm() as session:
        assert str(await SettingsService(session, env.settings).get_markup_percent()) == "150"

    # Valor inválido: aviso claro, sin romper el panel
    await admin.press("Volver al panel")
    await admin.press("Precios")
    await admin.press("Comisión")
    await admin.send("no-es-un-numero")
    assert "no válido" in admin.text()

    # v1.6.4: las reglas por categoría desaparecieron del panel — el control
    # de precio es recargo global + precio directo por producto (Catálogo).
    await admin.press("Volver al panel")
    await admin.press("Precios")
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

    await admin.press("Catálogo")
    # La lista muestra MI costo y MI precio de venta (auto = costo + recargo).
    assert f"Costo ${cost / 100:.2f}/{unit}" in admin.text()
    assert f"Venta ${(2 * cost) / 100:.2f}/{unit} (auto)" in admin.text()
    await admin.press("Precio")
    assert f"Tu costo: ${cost / 100:.2f}/{unit} (verificado)" in admin.text()
    assert "Precio actual: automático (costo + recargo global)" in admin.text()
    await admin.send("0.90")
    assert "Precio de venta del producto #" in admin.text()
    assert "(tu precio)" in admin.text()

    async with env.sm() as session:
        product = (await session.execute(select(Product).order_by(Product.id))).scalars().first()
        assert product.price_override_cents == 90

    # «quitar» vuelve al precio automático
    await admin.press("Volver al panel")
    await admin.press("Catálogo")
    await admin.press("Precio")
    assert "tu precio directo" in admin.text()
    await admin.send("quitar")
    async with env.sm() as session:
        product = (await session.execute(select(Product).order_by(Product.id))).scalars().first()
        assert product.price_override_cents is None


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
    assert "motivo de suspensión" in admin.text().lower()
    await admin.send("prueba de suspensión")
    assert "suspendido" in admin.text().lower()

    async with env.sm() as session:
        target = await session.get(User, victim.id)
        assert target.status == "suspended"
        assert "prueba de suspensión" in target.suspension_reason
    # El usuario fue notificado
    assert any("suspendida" in m for _, m in env.notifier.user_messages)

    # Reactivación desde la ficha
    await admin.press("Volver al panel")
    await admin.press("Clientes")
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

    # Ticket: ver el detalle NO fuerza el modo respuesta (v1.1)
    await admin.press("Alertas")
    await admin.press("Ticket #")
    assert "Ticket #" in admin.text()
    assert "Envía tu respuesta" not in admin.text()
    await admin.press("Responder")
    assert "Envía tu respuesta" in admin.text()
    await admin.send("Reinicia el plan y prueba de nuevo.")
    assert "Respuesta enviada" in admin.text()
    assert any("Reinicia el plan" in m for _, m in env.notifier.user_messages)

    # Abuso: ver y resolver
    await admin.press("Volver al panel")
    await admin.press("Alertas")
    assert "Reportes de abuso: 1" in admin.text()
    await admin.press("Reporte")
    assert "Reporte de abuso" in admin.text()
    await admin.press("Resolver")
    await admin.send("Caso revisado y cerrado.")
    assert "Reporte #1 cerrado" in admin.text()


async def test_admin_mantenimiento_y_entradas_de_datos(env, monkeypatch):
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    await admin.press("Mantenimiento")
    live_before = "ON" in admin.text()
    await admin.press("Aprovisionamiento")
    assert admin.answers_with("Aprovisionamiento real: " + ("OFF" if live_before else "ON"))
    # v1.1.1: reactivar el gate con proveedor/pasarela simulados avisa de que
    # la puerta comercial bloqueará las ventas en producción.
    await admin.press("Aprovisionamiento")
    if live_before:
        assert admin.answers_with("Gate ON")
    else:
        assert admin.answers_with("Aprovisionamiento real: ON")
    # Se restaura el estado original
    await admin.press("Aprovisionamiento")
    assert admin.answers_with("Aprovisionamiento real: " + ("OFF" if live_before else "ON"))

    # Entrada de balance manual con cancelación disponible
    await admin.press("Balance manual")
    assert "balance manual" in admin.text().lower()
    assert admin.has_button("Cancelar")
    await admin.send("50.00")
    assert "Balance manual del proveedor" in admin.text()

    await admin.press("Volver al panel")
    await admin.press("Mantenimiento")
    await admin.press("Umbral saldo")
    await admin.send("10.00")
    assert "Umbral de alerta" in admin.text()


async def test_admin_navegacion_corta_entrada_pendiente(env, monkeypatch):
    """Un admin a mitad de una entrada que navega: el flujo queda limpio."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    # Empieza una entrada de precio…
    await admin.press("Catálogo")
    await admin.press("Precio")
    # …pero navega sin completarla (cancelar vuelve al dashboard)
    await admin.press("Cancelar")
    assert "Dashboard" in admin.text()

    # El siguiente texto NO se aplica como valor de ajuste
    screen_before = admin.text()
    await admin.send("hola-mundo")
    assert admin.text() == screen_before
    assert "Valor actualizado" not in admin.text()
    assert "no válido" not in admin.text()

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
    assert "completed: 1" in admin.text()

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
    await client.press_data("adm:pricing:set:global_markup")
    await client.press_data("adm:catalog:toggle:1")
    await client.press_data("adm:incidents:ticket:1")
    assert client.text() == before

    from app.services.settings_service import SettingsService

    async with env.sm() as session:
        svc = SettingsService(session, env.settings)
        assert str(await svc.get_markup_percent()) == "100"  # intacto
    async with env.sm() as session:
        assert len(list((await session.execute(select(SupportTicket))).scalars())) == 0
