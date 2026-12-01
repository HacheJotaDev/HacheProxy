"""Regresiones de autenticación y entorno de NOWPayments (v1.1.1, ERROR-403).

Causa raíz del incidente real: la clave API se generó en el panel comercial
(producción) pero el cliente apuntaba al entorno sandbox
(NOWPAYMENTS_SANDBOX=true por defecto). Sandbox y producción son entornos
SEPARADOS con credenciales propias: la clave «no existe» en el sandbox y la
pasarela responde 403 «Invalid api key» aunque la clave sea válida.

Aquí se verifica:
- El 403 no deja pedidos colgados ni bloquea al usuario (pedido cancelado,
  mensaje comprensible, reintento inmediato posible).
- El diagnóstico técnico llega al admin SIEMPRE sanitizado (sin claves).
- La validación de credenciales es de SOLO LECTURA (sin facturas/pagos).
- Un IPN firmado con el secreto compartido pero de OTRO proyecto se ignora
  sin tocar pedidos, contabilidad ni notificaciones.
- La puerta comercial impide ventas reales apoyadas en precios simulados.
"""

from __future__ import annotations

import json

from sqlalchemy import func, select

from app.config import build_settings
from app.db.models import AuditLog, LedgerEntry, Order, Payment, WebhookEvent
from app.integrations.nowpayments.ipn import compute_ipn_signature
from app.integrations.nowpayments.mock import MockNowPaymentsClient
from app.integrations.nowpayments.schemas import NpError
from app.services.orders import CommercialGateError
from tests.conftest import make_paid_order, make_user, seed_catalog
from tests.integration.tg_client import make_client

# Clave falsa inyectada SOLO para verificar que nunca se filtra por pantallas,
# logs de pruebas ni notificaciones. No es una credencial real.
FAKE_KEY = "FAKE-KEY-NUNCA-PUBLICAR"


class RejectingNp(MockNowPaymentsClient):
    """Simula el incidente real: la clave pertenece a otro entorno y la
    pasarela responde 403 «Invalid api key» en las llamadas autenticadas."""

    def __init__(self, status_code: int = 403):
        super().__init__(ipn_secret="test-ipn-secret", min_amount=2.0)
        self.status_code = status_code

    async def create_invoice(self, **kwargs):
        raise NpError(
            f"NOWPayments {self.status_code} en POST /invoice: Invalid api key",
            status_code=self.status_code,
        )

    async def get_merchant_currencies(self):
        raise NpError(
            f"NOWPayments {self.status_code} en GET /merchant/crypto-currencies: Invalid api key",
            status_code=self.status_code,
        )


async def _buy_flow(client):
    """Recorrido completo hasta pulsar «Acepto» (sin monedas configuradas)."""
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")


async def test_403_invalid_api_key_regresion(env, monkeypatch):
    """HTTP 403 «Invalid api key»: pedido cancelado, mensaje claro, sin fugas."""
    await seed_catalog(env)
    env.settings.nowpayments_api_key = FAKE_KEY
    env.container.np = RejectingNp(403)
    client = await make_client(env, monkeypatch, 111)
    await client.start()
    await _buy_flow(client)

    # El cliente recibe un mensaje comprensible, no «error inesperado»
    assert "pasarela de pagos no está disponible" in client.text()
    assert "cancelado" in client.text()
    # Sin detalles técnicos ni credenciales en la pantalla del cliente
    assert "403" not in client.text()
    assert FAKE_KEY not in client.raw_text()

    # Base de datos: el pedido NO queda colgado en awaiting_payment
    async with env.sm() as session:
        orders = list((await session.execute(select(Order))).scalars())
        assert len(orders) == 1
        assert orders[0].status == "cancelled"
        payments = list((await session.execute(select(Payment))).scalars())
        assert payments == []
        actions = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
        assert "order.aborted_invoice_failure" in actions

    # El admin recibió el diagnóstico técnico, sanitizado
    alerts = " || ".join(env.notifier.admin_messages)
    assert "403" in alerts
    assert "entorno configurado: sandbox" in alerts
    assert "HJ-" in alerts  # número de pedido presente
    assert FAKE_KEY not in alerts
    assert "x-api-key" not in alerts


async def test_tras_fallo_de_factura_el_cliente_puede_reintentar(env, monkeypatch):
    """Una factura rechazada no bloquea: el reintento funciona de inmediato."""
    await seed_catalog(env)
    env.container.np = RejectingNp(403)
    client = await make_client(env, monkeypatch, 222)
    await client.start()
    await _buy_flow(client)
    assert "no está disponible" in client.text()

    # La pasarela se recupera: el reintento inmediato funciona
    env.container.np = MockNowPaymentsClient(ipn_secret="test-ipn-secret", min_amount=2.0)
    await client.press("Volver al menú")
    await _buy_flow(client)
    assert "Factura de pago" in client.text()

    # Un pedido cancelado por el fallo + uno nuevo esperando pago: sin bloqueos
    async with env.sm() as session:
        statuses = dict(
            (o.number, o.status)
            for o in (await session.execute(select(Order))).scalars()
        )
        assert sorted(statuses.values()) == ["awaiting_payment", "cancelled"]


def test_entorno_nowpayments_seleccion_por_flag():
    """El flag de sandbox decide la URL base y la etiqueta de entorno."""
    sandbox = build_settings(_env_file=None, nowpayments_sandbox=True)
    live = build_settings(_env_file=None, nowpayments_sandbox=False)
    assert sandbox.nowpayments_base_url == "https://api-sandbox.nowpayments.io/v1"
    assert sandbox.nowpayments_environment == "sandbox"
    assert live.nowpayments_base_url == "https://api.nowpayments.io/v1"
    assert live.nowpayments_environment == "producción"


def test_validate_runtime_avisa_del_desajuste_clave_entorno():
    """Con clave configurada se avisa SIEMPRE del entorno: la trampa del 403."""
    s = build_settings(_env_file=None, nowpayments_api_key="k-de-prueba")
    msgs = " ".join(s.validate_runtime())
    assert "sandbox" in msgs
    assert "403" in msgs
    s_live = build_settings(_env_file=None, nowpayments_api_key="k-de-prueba", nowpayments_sandbox=False)
    assert "producción" in " ".join(s_live.validate_runtime())
    # Sin clave no hay aviso (modo mock)
    assert not any("403" in m for m in build_settings(_env_file=None).validate_runtime())


async def test_verify_gateway_auth_readonly_ok_sin_efectos(env):
    """La validación de credenciales es de solo lectura: no crea nada."""
    await seed_catalog(env)
    env.settings.nowpayments_api_key = FAKE_KEY
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.verify_gateway_auth()
        assert result["ok"] is True
        assert result["status"] == "ok"
        assert result["environment"] == "sandbox"
        assert result["base_url"].startswith("https://api-sandbox.nowpayments.io")
        # Sin efectos: ninguna factura, pago, pedido ni evento de webhook
        assert (await session.execute(select(func.count(Order.id)))).scalar_one() == 0
        assert (await session.execute(select(func.count(Payment.id)))).scalar_one() == 0
        assert (await session.execute(select(func.count(WebhookEvent.id)))).scalar_one() == 0


async def test_verify_gateway_auth_403_con_diagnostico_de_entorno(env):
    """El 403 en la comprobación read-only queda clasificado como error de auth."""
    await seed_catalog(env)
    env.settings.nowpayments_api_key = FAKE_KEY
    env.container.np = RejectingNp(403)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.verify_gateway_auth()
        assert result["ok"] is False
        assert result["status"] == "auth_error"
        assert result["http_status"] == 403
        assert result["environment"] == "sandbox"
        assert FAKE_KEY not in result["hint"]
        # Tampoco aquí se creó nada
        assert (await session.execute(select(func.count(Payment.id)))).scalar_one() == 0


async def test_boton_admin_probar_credenciales_solo_lectura(env, monkeypatch):
    """Panel: «Probar credenciales» muestra entorno y resultado sin claves."""
    await seed_catalog(env)
    env.settings.nowpayments_api_key = FAKE_KEY
    admin = await make_client(env, monkeypatch, 999)
    await admin.start()
    await admin.send("/admin")

    # Caso sano: autenticación correcta, entorno y modo visibles
    # (v1.6.5: «Credenciales» vive directo en el dashboard)
    await admin.press("Credenciales")
    assert "Prueba de credenciales (solo lectura)" in admin.text()
    assert "✅ autenticación correcta" in admin.text()
    assert "sandbox" in admin.text()
    assert "api-sandbox.nowpayments.io" in admin.text()
    assert "nunca se muestra" in admin.text()
    assert "no se crea ninguna factura" in admin.text()
    # v1.2.0: la pasarela simulada queda etiquetada como tal
    assert "SIMULADA (mock)" in admin.text()
    assert FAKE_KEY not in admin.raw_text()

    # Caso 403 (incidente real): rechazo clasificado
    env.container.np = RejectingNp(403)
    await admin.press("Repetir prueba")
    assert "⛔ rechazada (HTTP 403)" in admin.text()
    assert "rechazó la consulta de solo lectura" in admin.text()
    assert FAKE_KEY not in admin.raw_text()
    # Sin HPROXY_API_KEY el proveedor queda identificado como sin clave real
    assert "sin clave real configurada" in admin.text()

    # Y no se creó ninguna factura en toda la comprobación
    async with env.sm() as session:
        assert (await session.execute(select(func.count(Payment.id)))).scalar_one() == 0


async def test_cliente_np_mapea_403_a_nperror_sin_exponer_clave(monkeypatch):
    """El cliente HTTP convierte el 403 en NpError con status_code, sin filtrar la clave."""
    import httpx

    from app.integrations.nowpayments import NowPaymentsClient

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api-sandbox.nowpayments.io"
        return httpx.Response(403, json={"message": "Invalid api key"})

    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: original_client(transport=transport, **kw),
    )
    np = NowPaymentsClient("clave-secreta-de-prueba", "https://api-sandbox.nowpayments.io/v1")
    try:
        try:
            await np.create_invoice(price_amount=1.0, price_currency="usd", order_id="X-1")
            raise AssertionError("debía fallar con NpError")
        except NpError as exc:
            assert exc.status_code == 403
            assert "Invalid api key" in str(exc)
            assert "clave-secreta-de-prueba" not in str(exc)
    finally:
        await np.aclose()


async def test_sondeo_de_entornos_recomienda_el_cambio(env, monkeypatch):
    """403 en el entorno configurado + éxito en el otro → recomendación concreta.

    Reproduce el incidente real con transportes por host: la clave funciona
    contra producción pero el entorno configurado es sandbox. El sondeo es de
    SOLO LECTURA (GET /merchant/coins) y nunca expone la clave.
    """
    import httpx

    from app.integrations.nowpayments import NowPaymentsClient
    from app.services.orders import OrderService
    from app.services.payments import PaymentService
    from app.services.settings_service import SettingsService
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.nowpayments.io":
            return httpx.Response(200, json={"currencies": ["btc"]})
        return httpx.Response(403, json={"message": "Invalid api key"})

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: original(transport=transport, **kw),
    )
    env.settings.nowpayments_api_key = FAKE_KEY  # clave REAL simulada (solo host)
    np = NowPaymentsClient(FAKE_KEY, "https://api-sandbox.nowpayments.io/v1")
    try:
        async with env.sm() as session:
            svc = SettingsService(session, env.settings)
            orders = OrderService(session, env.settings, svc, env.hp, env.notifier, env.container.secret_box)
            service = PaymentService(session, env.settings, svc, np, env.hp, env.notifier, orders)
            result = await service.verify_gateway_auth()
        assert result["ok"] is False
        assert result["status"] == "auth_error"
        assert result["http_status"] == 403
        # El sondeo del otro entorno (producción) SÍ funcionó con la misma clave
        assert result["alt_ok"] is True
        assert result["alt_http_status"] == 200
        # Recomendación definitiva, sin exponer la clave
        assert "NOWPAYMENTS_SANDBOX=false" in result["recommendation"]
        assert FAKE_KEY not in result["recommendation"]
        assert FAKE_KEY not in result["hint"]
    finally:
        await np.aclose()


async def test_ipn_de_proyecto_ajeno_se_ignora(env):
    """El IPN Secret se comparte con otro proyecto: un callback ajeno (firma
    válida, factura de OTRO proyecto) se ignora sin tocar nada."""
    await seed_catalog(env)
    user = await make_user(env, 333)
    invoice_id, outcome = await make_paid_order(env, user, quantity=5, enable_live=True)
    assert outcome["status"] == "processed"

    async with env.sm() as session:
        ledger_before = (await session.execute(select(func.count(LedgerEntry.id)))).scalar_one()
        order_before = (
            await session.execute(select(Order))
        ).scalar_one()

    # Payload firmado con el MISMO secreto (proyecto hermano) pero con una
    # factura que NO existe en esta base de datos.
    foreign = {
        "invoice_id": "other-project-invoice-777",
        "payment_id": "other-project-payment-777",
        "payment_status": "finished",
        "price_amount": 5.0,
        "price_currency": "usd",
        "pay_currency": "btc",
        "actually_paid": 0.005,
        "outcome_amount": 5.0,
        "outcome_currency": "usd",
        "order_id": "OTHER-PROJECT-ORDER",
        "purchase_id": "pc_other",
    }
    signature = compute_ipn_signature(foreign, "test-ipn-secret")
    alerts_before = list(env.notifier.admin_messages)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.payments.handle_ipn(
            json.dumps(foreign, sort_keys=True).encode(), signature
        )
        await session.commit()
        assert result["status"] == "ignored"
        assert result.get("reason") == "unknown_payment"
        event = (await session.execute(select(WebhookEvent))).scalars().all()[-1]
        assert event.signature_valid is True
        assert event.status == "ignored"

        # Nada cambió: pedido intacto, contabilidad intacta, sin pagos nuevos
        order_after = (await session.execute(select(Order))).scalar_one()
        assert order_after.status == order_before.status == "completed"
        ledger_after = (await session.execute(select(func.count(LedgerEntry.id)))).scalar_one()
        assert ledger_after == ledger_before

    # Sin notificaciones nuevas a los administradores por un IPN ajeno
    assert env.notifier.admin_messages == alerts_before


async def test_puerta_comercial_bloquea_precios_simulados_en_produccion(env):
    """En producción, LIVE activo con proveedor/pasarela simulados: bloqueado."""
    await seed_catalog(env)
    user = await make_user(env, 505)
    env.settings.app_env = "production"  # como en la VPS real
    try:
        async with env.sm() as session:
            bundle = env.container.bundle(session)
            product = await bundle.catalog.get_by_provider_id("residential-lite")
            # live_orders_enabled=True (fixture) + hproxy mock + sin clave NP
            try:
                await bundle.orders.create_order(
                    user, product, 5, terms_version="1.0-20261130"
                )
                raise AssertionError("la puerta comercial debía bloquear")
            except CommercialGateError as exc:
                assert "simulado" in str(exc)
            # Ningún pedido llegó a crearse
            assert (await session.execute(select(func.count(Order.id)))).scalar_one() == 0
    finally:
        env.settings.app_env = "development"
