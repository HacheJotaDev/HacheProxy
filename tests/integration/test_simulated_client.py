"""Recorrido del bot con un cliente simulado de Telegram (v1.1).

Cubre los requisitos de validación: «cliente simulado que recorre los menús y
verifica cada botón», acciones inválidas, usuarios no autorizados, pulsaciones
repetidas y recuperación ante excepciones. Todo pasa por el dispatcher real
(middlewares + routers + FSM + base de datos), sin red.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.db.models import Order, User
from app.services import users as users_service
from app.services.catalog import CatalogService
from app.services.settings_service import SettingsService
from tests.conftest import make_user, seed_catalog
from tests.integration.tg_client import make_client


async def _seed_two(env):
    """Catálogo mock con un producto per_gb y otro per_ip habilitados.

    v1.4.0: como el arranque real, tras sincronizar se verifican los costes
    contra el price door — el mock (igual que la API real) no publica coste
    en /products, y sin verificación los productos quedan «pendientes».
    """
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        result = await bundle.catalog.verify_costs(env.hp)
        assert result["verified"] >= 2
        for pid in ("residential-lite", "isp-dedicated"):
            product = await bundle.catalog.get_by_provider_id(pid)
            product.enabled = True
        await session.commit()


async def test_menu_principal_y_pantallas_informativas(env, monkeypatch):
    """Todas las pantallas del menú responden y tienen salida al menú."""
    client = await make_client(env, monkeypatch, 111)
    await client.start()
    assert "HacheProxy" in client.text()
    # v1.3.0: sin aviso de modo demostración en el menú comercial (el arranque
    # ya se niega sin integraciones reales; los mocks viven solo en pruebas).
    assert "simulado" not in client.text()
    assert client.has_button("Comprar proxies")

    # v1.5.0: menú minimal — SOLO las 4 acciones del cliente; nada de guía,
    # términos sueltos, cuenta ni pantalla de facturas.
    labels = [b.get("text") or "" for b in client.buttons()]
    assert labels == [
        "🛒 Comprar proxies", "📦 Mis proxies",
        "📋 Mis pedidos", "📞 Soporte",
    ], labels

    # Condiciones: accesibles desde Soporte (no desde el menú principal)
    await client.press("Soporte")
    assert "Soporte" in client.text()
    await client.press("Condiciones de uso")
    assert "Condiciones de uso" in client.text()
    assert "versión" in client.text()
    await client.press("Volver al menú")
    assert "Menú principal" in client.text()

    # Estados vacíos con salida directa
    await client.press("Mis pedidos")
    assert "pedidos" in client.text()
    await client.press("Volver al menú")
    await client.press("Mis proxies")
    assert "Aún no tienes proxies" in client.text()
    await client.press("Volver al menú")


async def test_soporte_contacto_directo_sin_tickets(env, monkeypatch):
    """v1.5.0: soporte directo por Telegram — SIN flujo de tickets interno.

    El contacto oficial aparece como botón URL (uno de soporte y el canal de
    abuso/reclamaciones) junto a las condiciones; la base de datos conserva
    los tickets históricos sin que exista flujo para crear otros.
    """
    env.settings.support_username = "soporte_demo"
    client = await make_client(env, monkeypatch, 111)
    await client.start()
    await client.press("Soporte")
    # Contacto directo con el username configurado (canal único y oficial)
    urls = [b.get("url") for b in client.buttons() if b.get("url")]
    assert urls == ["https://t.me/soporte_demo", "https://t.me/soporte_demo"], urls
    assert "@soporte_demo" in client.text()
    # Canal de abuso/reclamaciones + condiciones accesibles
    assert client.has_button("Reportar abuso")
    assert client.has_button("Condiciones de uso")
    # SIN flujo de tickets: no queda ningún botón que abra uno
    assert not client.has_button("Abrir un ticket")
    await client.press("Volver al menú")
    assert "Menú principal" in client.text()


async def test_soporte_sin_contacto_configurado_avisa_al_admin(env, monkeypatch):
    """Sin SUPPORT_USERNAME: aviso honesto (sin datos ficticios) + alerta admin."""
    client = await make_client(env, monkeypatch, 111)
    await client.start()
    await client.press("Soporte")
    assert "no está configurado" in client.text()
    assert not [b for b in client.buttons() if b.get("url")]
    assert client.has_button("Condiciones de uso")
    assert any("SUPPORT_USERNAME" in m for m in env.notifier.admin_messages)
    await client.press("Volver al menú")


async def test_compra_per_gb_completa_y_cancelacion_de_pedido(env, monkeypatch):
    """Flujo completo: catálogo → cantidad → cotización → factura → verificar → cancelar."""
    await _seed_two(env)
    client = await make_client(env, monkeypatch, 111)
    await client.start()

    await client.press("Comprar proxies")
    assert "Elige una categoría" in client.text()
    await client.press("Residencial")
    assert "Elige un producto" in client.text()
    await client.press("Residencial Lite")
    assert "Residencial Lite" in client.text()
    await client.press("Elegir cantidad")
    assert "Cantidad" in client.text()

    # Controles de cantidad funcionan y el indicador no contiene HTML (BUG-105)
    await client.press("+")
    assert client.has_button("2 GB")
    await client.press("−")
    await client.press("Mínimo")
    assert client.has_button("1 GB")
    for b in client.buttons():
        assert "<" not in (b.get("text") or ""), b

    await client.press("Cotizar")
    assert "Resumen del pedido" in client.text()
    await client.press("Acepto")
    assert "Factura de pago" in client.text()
    # v1.5.0: la URL de la factura hospedada vive en el botón «Pagar ahora»
    pay_now = [b for b in client.buttons() if b.get("url")]
    assert pay_now and "Pagar ahora" in pay_now[0]["text"]

    # Verificación manual contra la API oficial (mock): sigue esperando pago
    await client.press("Ya pagué")
    assert "Esperando pago" in client.text()

    # Cancelación del pedido pendiente
    await client.press("Cancelar pago")
    assert "Pedido cancelado" in client.text()

    # Base de datos: un único pedido, cancelado, con factura registrada
    async with env.sm() as session:
        from app.db.models import Payment

        orders = list((await session.execute(select(Order))).scalars())
        assert len(orders) == 1
        assert orders[0].status == "cancelled"
        assert orders[0].user_id is not None
        payment = (await session.execute(
            select(Payment).where(Payment.order_id == orders[0].id)
        )).scalar_one()
        assert payment.invoice_id
        assert payment.invoice_status == "waiting"


async def test_compra_per_ip_pais_periodo_y_cancelacion_en_cada_paso(env, monkeypatch):
    """Producto per_ip: país → periodo → cantidad; cancelación funciona en cada paso."""
    await _seed_two(env)
    client = await make_client(env, monkeypatch, 222)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("ISP")
    await client.press("ISP dedicado")
    await client.press("Elegir país y periodo")

    # Paso país (BUG-103 relacionado: guard de producto presente)
    assert "Elige el país" in client.text()
    await client.press("DEU")
    assert "Periodo" in client.text()
    await client.press("30 días")
    assert "Cantidad" in client.text()
    await client.press("Cotizar")
    assert "Resumen del pedido" in client.text()
    assert "DEU" in client.text()
    assert "30 días" in client.text()
    await client.press("Cancelar")
    assert "cancelada" in client.text().lower()

    # Cancelación desde el paso país
    await client.press("Comprar proxies")
    await client.press("ISP")
    await client.press("ISP dedicado")
    await client.press("Elegir país y periodo")
    await client.press("Cancelar")
    assert "cancelada" in client.text().lower()

    # Cancelación desde el paso periodo
    await client.press("Comprar proxies")
    await client.press("ISP")
    await client.press("ISP dedicado")
    await client.press("Elegir país y periodo")
    await client.press("USA")
    await client.press("Cancelar")
    assert "cancelada" in client.text().lower()


async def test_cantidad_manual_valida_e_invalida(env, monkeypatch):
    """Entrada por texto: valores fuera de rango rechazados; válido llega a cotización."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 333)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")

    await client.send("abc")
    assert "Escribe un número" in client.text()
    await client.send("999")
    assert "máxima" in client.text().lower()
    await client.send("5")
    assert "Resumen del pedido" in client.text()


async def test_doble_clic_en_aceptar_crea_un_solo_pedido(env, monkeypatch):
    """Anti doble-clic: dos «Aceptar» concurrentes = un pedido (BUG-109)."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 444)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")

    # Extrae el callback_data real del botón «Aceptar» y pulsa dos veces a la vez
    button = client.find_button("Acepto")
    data = button["callback_data"]
    await asyncio.gather(client.press_data(data), client.press_data(data))

    # La segunda pulsación recibió el aviso de ocupado
    assert client.answers_with("Espera a que termine")

    # Solo un pedido y una factura en la base de datos
    async with env.sm() as session:
        from app.db.models import Payment

        orders = list((await session.execute(select(Order))).scalars())
        assert len(orders) == 1
        payments = list((await session.execute(
            select(Payment).where(Payment.order_id == orders[0].id)
        )).scalars())
        assert len(payments) == 1


async def test_cliente_normal_no_accede_al_panel(env, monkeypatch):
    """Un cliente sin rol admin no ve ni ejecuta funciones administrativas."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 555)
    await client.start()

    # El menú del cliente no muestra la entrada del panel
    assert not client.has_button("Panel de administración")

    # /admin queda filtrado: ninguna pantalla nueva
    before = client.text()
    await client.send("/admin")
    assert client.text() == before

    # Callbacks admin fabricados: filtrados por AdminFilter en el router
    await client.press_data("adm:dash")
    await client.press_data("adm:catalog:toggle:1")
    await client.press_data("adm:maintenance:toggle_live")
    assert client.text() == before
    assert "Dashboard" not in client.text()

    # Sin cambios administrativos en la base de datos
    async with env.sm() as session:
        svc = SettingsService(session, env.settings)
        assert await svc.get_live_orders_enabled() is True  # live del fixture


async def test_usuario_suspendido_bloqueado_en_compra(env, monkeypatch):
    await seed_catalog(env)
    user = await make_user(env, 666)
    async with env.sm() as session:
        target = await session.get(User, user.id)
        await users_service.suspend(session, target, "prueba automatizada", actor_id=999)
        await session.commit()

    client = await make_client(env, monkeypatch, 666)
    await client.start()
    await client.press("Comprar proxies")
    assert "suspendida" in client.text().lower()
    assert "prueba automatizada" in client.text()
    await client.press("Volver al menú")


async def test_recuperacion_ante_excepcion_de_handler(env, monkeypatch):
    """Una excepción no gestionada no cuelga al usuario ni al bot (v1.1)."""

    async def boom(self):
        raise RuntimeError("fallo-simulado-de-handler")

    monkeypatch.setattr(CatalogService, "enabled_categories", boom)
    client = await make_client(env, monkeypatch, 777)
    await client.start()
    await client.press("Comprar proxies")

    # El callback recibió el toast de error (no queda el spinner eterno)
    assert client.answers_with("Error temporal")
    # El administrador fue notificado de verdad
    assert any("fallo-simulado-de-handler" in m for m in env.notifier.admin_messages)
    # El bot sigue operativo: la navegación responde después del fallo
    await client.press("Mis pedidos")
    assert "pedidos" in client.text()


async def test_start_y_navegacion_limpian_estado_fsm(env, monkeypatch):
    """/start y «Menú principal» cortan flujos a medias (BUG-107/108)."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 888)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")  # estado: waiting_quantity

    # /start corta el flujo
    await client.start()
    after_start = client.text()
    # Un texto cualquiera ya no lo captura el flujo de cantidad
    await client.send("5")
    assert client.text() == after_start
    assert "Resumen del pedido" not in client.text()

    # Menú principal también corta el flujo desde cualquier pantalla
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Volver al menú")
    await client.send("5")
    assert "Resumen del pedido" not in client.text()

    # Y el flujo vuelve a funcionar limpio desde cero
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    assert "Resumen del pedido" in client.text()


async def test_seleccion_caducada_y_callbacks_invalidos(env, monkeypatch):
    """Callbacks con datos inválidos o caducados: mensaje claro y salida (BUG-110)."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 1000)
    await client.start()

    # Aceptar una compra que no existe en FSM: selección expirada con salida
    await client.press_data("conf:accept:99999")
    assert "expiró" in client.text()
    assert client.has_button("Volver al menú")
    await client.press("Volver al menú")

    # Producto inexistente: aviso y sin crash
    await client.press_data("qty:next:99999:1")
    assert client.answers_with("disponible")
    # Periodo corrupto (arg sin días): guard de BUG-103
    await client.press_data("prod:card:99999")
    assert client.answers_with("disponible") or client.answers_with("no disponible")

    # Callback desconocido (botón de una versión antigua): sin crash y sigue vivo
    await client.press_data("menu:accion_que_no_existe")
    await client.send("/help")
    # v1.5.0: /help muestra la misma bienvenida breve (sin manual largo)
    assert "HacheProxy" in client.text()
    assert client.has_button("Comprar proxies")


async def test_moneda_de_pago_explicita_y_automatica(env, monkeypatch):
    """Selección de criptomoneda: explícita, automática y control de mínimo."""
    await seed_catalog(env)
    async with env.sm() as session:
        await SettingsService(session, env.settings).set(
            "nowpayments_enabled_currencies", ["btc", "eth"]
        )
        await session.commit()

    client = await make_client(env, monkeypatch, 1111)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Acepto")

    # Pantalla de moneda con cancelación (antes sin salida posible)
    assert "Elige la criptomoneda de pago" in client.text()
    assert client.has_button("BTC") and client.has_button("ETH")
    await client.press("Cancelar compra")
    assert "cancelada" in client.text().lower()

    # Moneda explícita con importe por debajo del mínimo: vuelve a la selección
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Acepto")
    await client.press("BTC")
    assert "importe mínimo" in client.text()
    assert client.has_button("ETH")  # sin callejón sin salida: puede elegir otra

    # Con la moneda automática (sin mínimo aplicable): factura correcta
    await client.press("Elegir moneda al pagar")
    assert "Factura de pago" in client.text()


async def test_preActivacion_sin_pagos_con_live_desactivado(env, monkeypatch):
    """v1.3.1: con LIVE_ORDERS_ENABLED=false no se acepta ningún pago real.

    El catálogo se anuncia en pre-activación ya al entrar, y al confirmar la
    compra NO se crea ningún pedido ni se genera factura alguna.
    """
    await seed_catalog(env)
    async with env.sm() as session:
        await SettingsService(session, env.settings).set("live_orders_enabled", False)
        await session.commit()

    client = await make_client(env, monkeypatch, 2222)
    await client.start()
    await client.press("Comprar proxies")
    assert "Pre-activación" in client.text()  # aviso ya en el catálogo
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Acepto")
    assert "Pre-activación" in client.text()
    assert "no se ha creado ningún pedido" in client.text()
    assert "Factura generada" not in client.text()

    # Bloqueo total, no cosmético: ningún pedido quedó en la base de datos.
    async with env.sm() as session:
        assert (await session.execute(select(Order))).scalars().first() is None


async def test_pedido_pagado_aparece_en_productos_y_historial(env, monkeypatch):
    """Tras un pedido completado: historial, facturas y «Mis productos» lo muestran."""
    from tests.conftest import make_paid_order

    await seed_catalog(env)
    user = await make_user(env, 3333)
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)
    assert outcome["status"] == "processed"

    client = await make_client(env, monkeypatch, 3333)
    await client.start()

    # Historial con el pedido y su pantalla de estado (v1.5.0: la pantalla
    # de facturas desapareció — el pedido es la vía única a su pago)
    await client.press("Mis pedidos")
    assert "HJ-" in client.text()
    await client.press("Ver estado")
    assert "Completado" in client.text()

    # Mis proxies con la entrega del plan
    await client.press("Volver al menú")
    await client.press("Mis proxies")
    await client.press("HJ-")
    assert "Entrega del pedido" in client.text()
    assert client.has_button("Generar líneas")

    # Generación de líneas: país → cantidad válida
    await client.press("Generar líneas")
    assert "Elige el país" in client.text()
    await client.press("US")
    assert "1–20" in client.text()
    await client.send("3")
    # La entrega llega como mensaje propio y luego el aviso de nuevas líneas
    assert client.visible("Líneas generadas")

