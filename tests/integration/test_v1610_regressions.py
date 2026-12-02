"""Regresiones v1.6.10 — ciclo comercial completo HProxy (BUG-01..BUG-08).

Contratos y respuestas REPRESENTATIVOS de la API oficial (spec OpenAPI +
llms-full verificados): envolvente {error, code, requestId}, amountCents vs
yourCostCents vs listCents vs marginCents, expected_amount_cents,
Idempotency-Key convergente, 409 already_applied / price_changed / duplicate,
402 customer_credit_insufficient / reseller_balance_insufficient.
Ninguna prueba mueve dinero real: todo sobre MockHProxyClient.

Secuencia estándar: el helper deja el pedido PAGADO y EN REVISIÓN (la puerta
comercial detiene el aprovisionamiento tras verificar el pago); cada prueba
ajusta sus perillas y ejecuta el reintento (como el admin/conciliador reales).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, LedgerEntry, Order, Payment
from app.services.settings_service import SettingsService
from tests.conftest import make_user, seed_catalog


async def _order_with_verified_payment(
    env, user, *, sale_unit: int, quantity: int = 1, product_id: str = "residential-lite"
) -> tuple[str, str, int]:
    """Pedido con precio de venta DIRECTO (venta Telegram) y pago verificado.

    El IPN finished llega con LIVE_ORDERS_ENABLED=false: el pago se verifica y
    el pedido queda EN REVISIÓN (puerta comercial) — el punto de partida de
    todas las pruebas de aprovisionamiento. Devuelve (invoice_id, number, id).
    """
    async def _inner() -> tuple[str, str, int]:
        async with env.sm() as session:
            # La facturación exige la puerta comercial abierta (por defecto
            # tras el env fixture; se re-fuerza por si una llamada anterior
            # la dejó cerrada).
            await SettingsService(session, env.settings).set("live_orders_enabled", True)
            await session.commit()
            bundle = env.container.bundle(session)
            product = await bundle.catalog.get_by_provider_id(product_id)
            product.price_override_cents = sale_unit  # precio de venta del dueño
            order, _quote = await bundle.orders.create_order(
                user, product, quantity, terms_version="test"
            )
            payment = await bundle.payments.create_invoice_for_order(order)
            await session.commit()
            invoice_id = payment.invoice_id
            number = order.number
            oid = order.id

        async with env.sm() as s2:
            # El IPN llega con la puerta CERRADA: el pago se verifica y el
            # aprovisionamiento queda detenido en revisión (punto de partida).
            await SettingsService(s2, env.settings).set("live_orders_enabled", False)
            await s2.commit()
            payload, signature = env.np.build_ipn_payload(invoice_id, "finished")
            async with env.sm() as s3:
                bundle3 = env.container.bundle(s3)
                await bundle3.payments.handle_ipn(json.dumps(payload).encode(), signature)
                await s3.commit()
        return invoice_id, number, oid

    return await _inner()


async def _retry(env, order_id: int) -> bool:
    """Reintento de aprovisionamiento desde un bundle/sesión nuevos."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        order = await session.get(Order, order_id)
        ok = await bundle.orders.admin_retry_provisioning(order, admin_id=999)
        await session.commit()
        return ok


def _customer_id(env, telegram_id: int) -> str:
    return env.settings.reseller_customer_id(telegram_id)


# ─────────────────────────── 1) compra normal, coste ≠ importe ───────────────────────────


@pytest.mark.asyncio
async def test_01_compra_normal_coste_e_importe_diferentes(env):
    """Venta 100c, importe comercial 50c, coste 40c: la orden debita el
    crédito del cliente (50) y el balance del revendedor (40); el libro
    registra ingreso 100 y coste 40; el crédito del cliente queda en 0."""
    await seed_catalog(env)
    user = await make_user(env, 610)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        assert order.total_cents == 100            # venta (histórico)
        assert order.provider_amount_cents == 50   # importe comercial (panel)
        assert order.provider_cost_cents == 40     # coste real (yourCostCents)
        assert env.hp._customer_credit[_customer_id(env, 610)] == 0
        assert env.hp.balance_cents == 50_000 - 40
        revenue = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        cost = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "cost")
        )).scalars().all()
        assert revenue[0].credit_cents == 100
        assert cost[0].debit_cents == 40


# ──────────────────── 2) precio Telegram 100 vs amountCents 50 (BUG-01) ────────────────────


@pytest.mark.asyncio
async def test_02_expected_amount_cents_es_el_importe_comercial_no_la_venta(env):
    """POST /orders recibe expected_amount_cents = amountCents (50), JAMÁS el
    precio de venta del bot (100): causa raíz del 409 price_changed real."""
    await seed_catalog(env)
    user = await make_user(env, 611)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.provider_order_id
        stored = env.hp._orders[order.provider_order_id]
        assert stored["expected_amount_cents"] == 50
        assert stored["expected_amount_cents"] != order.total_cents
        assert stored["amountCents"] == 50


# ────────────── 3) crédito ya aplicado con el mismo request_id (BUG-02) ──────────────


@pytest.mark.asyncio
async def test_03_already_applied_mismo_request_id_no_duplica(env):
    """Primera pasada: el abono aplica y la orden se detiene (fallos del
    proveedor). Reintento: el MISMO request_id responde 409 already_applied
    con la envolvente real; el servicio lo reconoce, NO genera request_id
    nuevo y el flujo completa — sin doble abono."""
    await seed_catalog(env)
    user = await make_user(env, 612)
    _invoice, number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.fail_order_attempts = 5  # el abono entra; la orden no
    assert await _retry(env, oid) is True
    assert f"grant-{number}" in env.hp._credit_movements  # el abono existe UNA vez
    env.hp.fail_order_attempts = 0
    assert await _retry(env, oid) is True  # reintento: same request_id → already_applied
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
    movements = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
    assert len(movements) == 1  # el reintento NO duplicó el abono


# ──────────── 4) otro 409 (duplicate) NO se trata como éxito (BUG-02/BUG-07) ────────────


@pytest.mark.asyncio
async def test_04_otro_409_duplicate_no_es_exito(env):
    """409 duplicate (clave ligada a otro cuerpo) NO es un éxito genérico:
    se deriva UNA clave versionada persistida y auditada; con clave nueva la
    orden se crea — sin repetir compras ni inventar éxitos."""
    await seed_catalog(env)
    user = await make_user(env, 613)
    _invoice, number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.duplicate_keys.add(number)  # la clave original responde 409 duplicate
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        assert order.idempotency_key == f"{number}-p2"  # derivada UNA vez
        assert len(env.hp._orders) == 1  # una sola compra
        audits = (await session.execute(
            select(AuditLog).where(AuditLog.action == "order.idempotency_key_derived")
        )).scalars().all()
        assert len(audits) == 1


# ───────────── 5) colisión de identificador de movimiento (BUG-02/BUG-05) ─────────────


@pytest.mark.asyncio
async def test_05_colision_de_request_id_lleva_a_revision_con_diagnostico(env):
    """Un request_id previamente usado con OTRO importe responde
    already_applied: NO se genera request_id nuevo y el crédito real NO cubre
    la orden → 402 customer_credit_insufficient → revisión con diagnóstico
    preciso (crédito, importe, faltante). Nunca se duplica crédito."""
    await seed_catalog(env)
    user = await make_user(env, 614)
    _invoice, number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    # Colisión previa: el request_id de esta orden ya existe con OTRO importe.
    env.hp._credit_movements[f"grant-{number}"] = {
        "amount_cents": 999, "direction": "grant", "customer": _customer_id(env, 614),
    }
    env.hp._customer_credit[_customer_id(env, 614)] = 30  # crédito real insuficiente
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "review"
        assert "customer_credit_insufficient" in (order.review_reason or "")
        assert "faltante" in (order.review_reason or "")
        # Sin compras ni abonos nuevos bajo esa colisión.
        assert len(env.hp._orders) == 0
        collisions = [t for t in env.hp._credit_movements.values()
                      if t["direction"] == "grant" and t["amount_cents"] == 999]
        assert len(collisions) == 1  # la colisión NO se replicó
        assert any("crédito operativo insuficiente" in m for m in env.notifier.admin_messages)


# ─────────────── 6) price_changed seguido de cotización válida (BUG-03) ───────────────


@pytest.mark.asyncio
async def test_06_price_changed_recotizacion_y_reintento_limitado(env):
    """409 price_changed OFICIAL (nada cobrado): re-cotización autoritativa,
    revalidación de política y reintento con el importe corregido — misma
    Idempotency-Key (convergencia oficial)."""
    await seed_catalog(env)
    user = await make_user(env, 615)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.price_changed_on["residential-lite"] = 60  # el panel pasa a 60c/GB
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        assert order.provider_amount_cents == 60
        assert order.total_cents == 100  # el precio pagado NO se modifica
        stored = env.hp._orders[order.provider_order_id]
        assert stored["expected_amount_cents"] == 60
        assert stored["idempotency_key"] == order.number  # clave estable
        audits = (await session.execute(
            select(AuditLog).where(AuditLog.action == "order.price_changed_corrected")
        )).scalars().all()
        assert len(audits) == 1


# ─────────────── 7) nuevo importe incompatible con lo pagado (BUG-03) ───────────────


@pytest.mark.asyncio
async def test_07_price_changed_incompatible_va_a_revision_sin_cobrar(env):
    """El nuevo importe (90c) SUPERIOR a lo pagado (50c): revisión humana;
    nada se cobra, el cliente no recibe ningún pedido de pago nuevo ni crédito
    no pagado."""
    await seed_catalog(env)
    user = await make_user(env, 616)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=50)
    env.hp.price_changed_on["residential-lite"] = 90  # panel sube a 90c > 50c pagados
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "review"
        assert "SUPERIOR a lo pagado" in (order.review_reason or "")
        assert len(env.hp._orders) == 0          # nada comprado
        assert env.hp.balance_cents == 50_000    # nada cobrado
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        # El único abono es el de 50c ANTES del price_changed: respaldado por
        # el pago real (50c). Jamás se abonan los 90c no pagados.
        assert [g["amount_cents"] for g in grants] == [50]
        assert any("importe de reposición cambió" in m for m in env.notifier.admin_messages)


# ───────────────────── 8) error sin estructura válida (BUG-06/BUG-07) ─────────────────────


@pytest.mark.asyncio
async def test_08_error_malformado_502_sin_envolvente(env):
    """502 con HTML crudo (sin {error, code}): reintento único con la MISMA
    clave (resultado incierto) y, si persiste, revisión — nunca crash ni
    interpretación inventada."""
    await seed_catalog(env)
    user = await make_user(env, 617)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.fail_malformed_attempts = 1  # transitorio: el reintento único recupera
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
    # Persistente: 502 también en el reintento → revisión
    user2 = await make_user(env, 618)
    _i2, _n2, oid2 = await _order_with_verified_payment(env, user2, sale_unit=100)
    env.hp.fail_malformed_attempts = 5
    assert await _retry(env, oid2) is True
    async with env.sm() as session:
        order = await session.get(Order, oid2)
        assert order.status == "review"
        assert "resultado no confirmado" in (order.review_reason or "")


# ─────────────────── 9) saldo insuficiente del CLIENTE (BUG-07) ───────────────────


@pytest.mark.asyncio
async def test_09_customer_credit_insufficient_diagnostico_sin_nuevo_pago(env):
    """Carrera real: la lectura del crédito dijo que cubría (100) pero al
    crear la orden el crédito real es 0 → 402 customer_credit_insufficient →
    revisión con diagnóstico (GET /customer, mecanismo documentado); el pago
    original verificado NO se toca y JAMÁS se pide otro pago."""
    await seed_catalog(env)
    user = await make_user(env, 619)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.credit_read_override[_customer_id(env, 619)] = 100  # lectura desfasada
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "review"
        assert "customer_credit_insufficient" in (order.review_reason or "")
        assert "faltante" in (order.review_reason or "")
        assert len(env.hp._orders) == 0  # nada comprado
        assert any("NO se le pide otro pago" in m for m in env.notifier.admin_messages)


# ────────────────── 10) saldo insuficiente del REVENDEDOR (BUG-07) ──────────────────


@pytest.mark.asyncio
async def test_10_reseller_balance_insufficient_pedido_recuperable(env):
    """402 reseller_balance_insufficient → revisión + alerta; tras recargar el
    balance, el reintento recupera el pedido desde la etapa pendiente sin
    duplicar el crédito ya abonado. Nunca se ejecuta un cargo extra para
    resolverlo automáticamente."""
    await seed_catalog(env)
    user = await make_user(env, 620)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.balance_cents = 0  # el balance se agota tras el abono del crédito
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "review"
        assert "CAPACIDAD OPERATIVA INSUFICIENTE" in (order.review_reason or "").upper()
        assert any("STOCK OPERATIVO INSUFICIENTE" in m.upper()
                   for m in env.notifier.admin_messages)
    # Recarga → reintento → completo (el grant fue idempotente: skip por saldo).
    env.hp.balance_cents = 50_000
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        movements = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(movements) == 1  # el abono no se duplicó


# ─────────────── 11) respuesta perdida tras aplicar crédito (BUG-05) ───────────────


@pytest.mark.asyncio
async def test_11_respuesta_perdida_tras_aplicar_credito(env):
    """El PUT de crédito SÍ aplica pero la respuesta se pierde (500): revisión;
    el reintento lee el crédito (GET /customer), ve el faltante cubierto,
    SALTA el abono (auditoría credit_skipped_residual) y completa sin
    duplicar el movimiento."""
    await seed_catalog(env)
    user = await make_user(env, 621)
    _invoice, number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.fail_next_credit_request.add(f"grant-{number}")
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "review"
        assert "crédito del cliente en la cuenta de aprovisionamiento" in (order.review_reason or "")
    assert env.hp._customer_credit[_customer_id(env, 621)] == 50  # SÍ se aplicó remotamente
    # Reintento: el crédito ya cubre el importe → skip → completa.
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1  # UNA sola aplicación
        skips = (await session.execute(
            select(AuditLog).where(AuditLog.action == "provider.credit_skipped_residual")
        )).scalars().all()
        assert len(skips) == 1


# ─────────────── 12) respuesta perdida tras crear la orden (BUG-05) ───────────────


@pytest.mark.asyncio
async def test_12_respuesta_perdida_tras_crear_orden(env):
    """Timeout con la orden ya creada: el reintento único con la MISMA clave
    converge; provider_order_id queda persistido; una sola orden remota y un
    solo cargo al coste."""
    await seed_catalog(env)
    user = await make_user(env, 622)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.fail_uncertain = True
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "provisioning"
        assert order.provider_order_id
        assert len(env.hp._orders) == 1


# ─────────────────── 13) reinicio entre etapas comerciales (BUG-05) ───────────────────


@pytest.mark.asyncio
async def test_13_reinicio_entre_etapas_continua_desde_lo_pendiente(env):
    """Cada etapa en una sesión nueva (reinicio): pago verificado → fallo;
    reintento (sesión nueva) abona el crédito → fallo; reintento final crea
    la orden. Nunca se repite una etapa ya completada."""
    await seed_catalog(env)
    user = await make_user(env, 623)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp.fail_order_attempts = 5
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "review"
        assert env.hp._customer_credit[_customer_id(env, 623)] == 50  # etapa crédito hecha
    env.hp.fail_order_attempts = 0
    assert await _retry(env, oid) is True  # sesión nueva: salta el crédito, crea la orden
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1  # la etapa de crédito NO se repitió


# ────────────────── 14) recuperación simultánea del mismo pedido (BUG-05) ──────────────────


@pytest.mark.asyncio
async def test_14_recuperacion_simultanea_solo_un_ganador(env):
    """Conciliador y administrador reintentan A LA VEZ: la transición atómica
    review→paid la gana UNO; no hay doble compra ni doble abono."""
    await seed_catalog(env)
    user = await make_user(env, 624)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    results = await asyncio.gather(_retry(env, oid), _retry(env, oid))
    assert sorted(results) == [False, True]  # exactamente un ganador (False < True)
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        assert len(env.hp._orders) == 1
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1


# ───────────────── 15) recuperación de un pedido antiguo en revisión (BUG-08) ─────────────────


@pytest.mark.asyncio
async def test_15_recuperacion_pedido_antiguo_en_revision(env):
    """Pedido antiguo detenido por un error de aprovisionamiento: se conserva
    el pago original (factura verificado finished), se reconocen los abonos
    previos y continúa desde la etapa pendiente sin factura nueva."""
    await seed_catalog(env)
    user = await make_user(env, 625)
    _invoice, number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    # Estado histórico: en revisión con el crédito de la era v1.6.9 ya abonado (100).
    async with env.sm() as session:
        order = await session.get(Order, oid)
        order.status = "review"
        order.review_reason = (
            "Error del proveedor al crear la orden: HProxy 409 en POST /orders: "
            "The price changed since you saw it. The total is now $0.50."
        )
        await session.commit()
    env.hp._credit_movements[f"grant-{number}"] = {
        "amount_cents": 100, "direction": "grant", "customer": _customer_id(env, 625),
    }
    env.hp._customer_credit[_customer_id(env, 625)] = 100
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        payments = (await session.execute(
            select(Payment).where(Payment.order_id == order.id)
        )).scalars().all()
        assert len(payments) == 1               # sin factura nueva
        assert payments[0].payment_status == "finished"
        assert order.total_cents == 100         # pago original intacto
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1                 # sin abono duplicado


# ─────────────── 16) pedido ya completado no se vuelve a comprar (BUG-05) ───────────────


@pytest.mark.asyncio
async def test_16_pedido_completado_no_recompra(env):
    """admin_retry sobre completado → no-op; poll repetido → sin dobles
    asientos ni doble compra remota."""
    await seed_catalog(env)
    user = await make_user(env, 626)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    assert await _retry(env, oid) is True  # se completa
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        bundle = env.container.bundle(session)
        assert await bundle.orders.admin_retry_provisioning(order, admin_id=999) is False
        # Poll repetido sobre un pedido ya completado: sin efectos dobles.
        await bundle.orders.poll_provider_order(order)
        await bundle.orders.poll_provider_order(order)
        await session.commit()
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        cost_entries = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "cost")
        )).scalars().all()
        assert len(cost_entries) == 1
        assert len(env.hp._orders) == 1  # una sola compra remota


# ─────────────────────── 17) conservación de importes históricos ───────────────────────


@pytest.mark.asyncio
async def test_17_importes_historicos_intactos_tras_recuperacion(env):
    """La recuperación jamás reescribe la cotización congelada de la venta:
    unit_price/subtotal/total/cost_quote quedan EXACTOS; un coste que sube por
    encima de la tolerancia DETIENE el pedido (revisión), no reescribe nada."""
    await seed_catalog(env)
    user = await make_user(env, 627)
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    async with env.sm() as session:
        order = await session.get(Order, oid)
        snapshot = {
            "unit": order.unit_price_cents, "subtotal": order.subtotal_cents,
            "total": order.total_cents, "cost": order.cost_quote_cents,
        }
    env.hp.cost_multiplier = 2.0  # el proveedor encarece después: no afecta al histórico
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "review"  # detenido por política de deriva, NO comprado
        assert "rentabilidad" in (order.review_reason or "")
        assert order.unit_price_cents == snapshot["unit"]
        assert order.subtotal_cents == snapshot["subtotal"]
        assert order.total_cents == snapshot["total"]
        assert order.cost_quote_cents == snapshot["cost"]


# ─────────────────────── 18) contabilidad de créditos residuales ───────────────────────


@pytest.mark.asyncio
async def test_18_credito_residual_no_genera_credito_no_previsto(env):
    """El residual histórico (100 abonados en la era v1.6.9) NO se revoca
    automáticamente: queda documentado; el pedido consume 50 y el siguiente
    pedido reutiliza el residual SIN abonar nada nuevo."""
    await seed_catalog(env)
    user = await make_user(env, 628)
    _invoice, number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    env.hp._credit_movements[f"grant-{number}"] = {
        "amount_cents": 100, "direction": "grant", "customer": _customer_id(env, 628),
    }
    env.hp._customer_credit[_customer_id(env, 628)] = 100
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        assert env.hp._customer_credit[_customer_id(env, 628)] == 50  # residual documentado
        skips = (await session.execute(
            select(AuditLog).where(AuditLog.action == "provider.credit_skipped_residual")
        )).scalars().all()
        assert len(skips) == 1
    # Segundo pedido del MISMO cliente: el residual (50) cubre el importe
    # comercial → sin abono nuevo, crédito a 0 tras la orden.
    _inv2, _n2, oid2 = await _order_with_verified_payment(env, user, sale_unit=100)
    assert await _retry(env, oid2) is True
    async with env.sm() as session:
        order2 = await session.get(Order, oid2)
        assert order2.status == "completed"
        assert env.hp._customer_credit[_customer_id(env, 628)] == 0
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1  # solo el histórico: el segundo pedido abonó 0


# ──────────────────── 19) diferenciación coste / precio / margen (BUG-04) ────────────────────


@pytest.mark.asyncio
async def test_19_coste_precio_y_margen_separados(env):
    """Tres cifras distintas, tres destinos distintos: venta 100 (ingreso del
    bot), importe comercial 50 (crédito del cliente), coste 40 (balance del
    revendedor). marginCents oficial = 10 en la cotización con cliente."""
    await seed_catalog(env)
    user = await make_user(env, 629)
    q = await env.hp.quote_price(
        "residential-lite", 1, reseller_customer_id=_customer_id(env, 629)
    )
    assert q.total_cents == 40            # yourCostCents
    assert q.order_amount_cents == 50     # amountCents (panel)
    assert q.margin_cents == 10           # margen del proveedor
    _invoice, _number, oid = await _order_with_verified_payment(env, user, sale_unit=100)
    assert await _retry(env, oid) is True
    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        assert order.total_cents == 100            # venta al cliente del bot
        assert order.provider_amount_cents == 50   # importe comercial
        assert order.provider_cost_cents == 40     # coste real
        # El balance del proveedor se debita por el COSTE (40), no por el importe.
        assert env.hp.balance_cents == 50_000 - 40


# ─────────────────── 20) regresión EXACTA del incidente HJ-20261201-4A99 ───────────────────


@pytest.mark.asyncio
async def test_20_regresion_exacta_del_incidente_real(env):
    """Incidente real reproducido de punta a punta con las cifras oficiales:
    residential-lite 1 GB, venta Telegram 100c, pago NOWPayments finished
    (6204855078), primer error 409 price_changed (total $0.50) y segundo error
    409 already_applied en PUT /customer/credit. La v1.6.10 recupera el pedido
    desde revisión: sin nuevo pago, sin factura nueva, sin doble abono."""
    await seed_catalog(env)
    user = await make_user(env, 630)
    _invoice, number, oid = await _order_with_verified_payment(env, user, sale_unit=100)

    # ── Estado exacto de producción tras v1.6.9 ──
    async with env.sm() as session:
        order = await session.get(Order, oid)
        order.status = "review"
        order.review_reason = (
            "Error del proveedor al crear la orden (resultado no confirmado): "
            "HProxy 409 en POST /orders: The price changed since you saw it. "
            "The total is now $0.50. Confirm the new total to place the order."
        )
        payment = (await session.execute(
            select(Payment).where(Payment.order_id == oid)
        )).scalar_one()
        payment.payment_id = "6204855078"       # payment_id real del incidente
        payment.payment_status = "finished"
        payment.is_final = True
        await session.commit()

    # El crédito de la era v1.6.9 (100c = precio de venta completo) YA estaba
    # aplicado en el proveedor con request_id grant-HJ-…; el reintento de
    # entonces respondió 409 already_applied y v1.6.9 lo trató como fallo.
    env.hp._credit_movements[f"grant-{number}"] = {
        "amount_cents": 100, "direction": "grant", "customer": _customer_id(env, 630),
    }
    env.hp._customer_credit[_customer_id(env, 630)] = 100

    # ── Recuperación v1.6.10 (procedimiento de Telegram del admin) ──
    assert await _retry(env, oid) is True

    async with env.sm() as session:
        order = await session.get(Order, oid)
        assert order.status == "completed"
        # Pago original intacto, sin factura nueva
        payments = (await session.execute(
            select(Payment).where(Payment.order_id == oid)
        )).scalars().all()
        assert len(payments) == 1 and payments[0].payment_id == "6204855078"
        assert payments[0].payment_status == "finished"
        # Importes separados y correctos
        assert order.total_cents == 100             # venta (histórico)
        assert order.provider_amount_cents == 50    # amountCents oficial ($0.50)
        assert order.provider_cost_cents == 40      # yourCostCents
        assert order.provider_order_id
        stored = env.hp._orders[order.provider_order_id]
        assert stored["expected_amount_cents"] == 50
        assert stored["idempotency_key"] == order.number
        # Movimientos: SOLO el abono histórico (100) — el reintento lo
        # reconoció vía saldo y no generó request_id nuevo.
        grants = [t for t in env.hp._credit_movements.values() if t["direction"] == "grant"]
        assert len(grants) == 1 and grants[0]["amount_cents"] == 100
        # Saldo interno del cliente tras la orden: 100 − 50 = 50 (residual
        # documentado por el sobreabono histórico, visible para el admin).
        assert env.hp._customer_credit[_customer_id(env, 630)] == 50
        skips = (await session.execute(
            select(AuditLog).where(AuditLog.action == "provider.credit_skipped_residual")
        )).scalars().all()
        assert len(skips) == 1
        # Libro: ingreso 100, coste 40 — sin doble contabilización.
        revenue = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "revenue")
        )).scalars().all()
        cost = (await session.execute(
            select(LedgerEntry).where(LedgerEntry.entry_type == "cost")
        )).scalars().all()
        assert len(revenue) == 1 and revenue[0].credit_cents == 100
        assert len(cost) == 1 and cost[0].debit_cents == 40
