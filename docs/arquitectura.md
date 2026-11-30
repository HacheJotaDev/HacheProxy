# Arquitectura de HJ Proxy Store v1.0.0

## Visión general

Aplicación Python 3.12 monoproceso, asíncrona, orientada a servicios. Un solo contenedor
aloja tres piezas coordinadas por `asyncio`:

1. **Bot de Telegram** (aiogram 3.x) — long polling por defecto, webhook opcional.
2. **API FastAPI** (uvicorn) — `/health`, IPN de NOWPayments, webhook Telegram opcional.
3. **Conciliador** (task asyncio) — re-verificación y recuperación de operaciones pendientes.

```
app/
├── main.py                  # composición: settings, engine, clientes, bot+api+conciliador
├── config.py                # Pydantic Settings (variables de entorno)
├── money.py                 # céntimos enteros, recargos, parsing USD
├── logging_setup.py         # JSON logging + filtro de secretos
├── db/
│   ├── base.py engine.py    # Base declarativa, JSON portable, engine/sessionmaker
│   └── models.py            # 12 tablas (users … abuse_reports)
├── services/
│   ├── container.py         # AppContainer → ServiceBundle (servicios por sesión)
│   ├── settings_service.py  # admin_settings con defaults por entorno
│   ├── pricing.py           # motor de precios (precedencia de reglas)
│   ├── catalog.py           # sincronización y consulta del catálogo
│   ├── orders.py            # ciclo de pedidos + aprovisionamiento + revisiones
│   ├── payments.py          # facturas, IPN, verificación, conciliación
│   ├── ledger.py            # libro contable inmutable y agregaciones
│   ├── users.py support.py abuse.py audit.py reports.py
│   ├── crypto.py            # Fernet para datos entregados
│   ├── notifier.py          # alertas admin / mensajes usuario
│   └── scheduler.py         # Reconciler
├── integrations/
│   ├── hproxy/              # schemas · client (httpx) · mock
│   └── nowpayments/         # schemas · client · ipn (firma) · mock
├── bot/
│   ├── middlewares.py       # RateLimit → DbSession → UserContext (+AdminFilter)
│   ├── keyboards.py states.py texts.py utils.py
│   └── handlers/            # start · purchase · products · billing · account · admin · admin_ops
└── api/main.py              # FastAPI: health + IPN + webhook Telegram
```

## Reglas de diseño

- **Dinero**: céntimos enteros (`int`) en DB y lógica; `Decimal` solo como valor
  intermedio con redondeo explícito (`ROUND_HALF_UP` para precios, `ROUND_CEILING`
  al absorber comisiones). Prohibido `float` para montos.
- **Idempotencia**: `orders.idempotency_key` (clave ante HProxy), `payments.invoice_id`
  único, `webhook_events(source, dedup_key)` único, `customer/credit` idempotente por
  `request_id`.
- **Transiciones atómicas**: `UPDATE orders SET status=X WHERE id=? AND status=Y`
  (y patrón análogo con `payments.is_final`). Dos actores concurrentes: uno solo gana.
- **Fuente de verdad del pago**: la API de NOWPayments. El IPN solo dispara la
  re-verificación; nunca se confía en el cuerpo del webhook para montos.
- **Proveedores detrás de Protocolos**: `HProxyClient` / `MockHProxyClient` y
  `NowPaymentsClient` / `MockNowPaymentsClient` comparten interfaz. Sin claves → mock.
- **Aislamiento por usuario**: todo método de consulta de pedidos/pagos recibe `user_id`.
- **Auditoría**: `audit.log()` en cada acción admin y operación financiera relevante.

## Modelo de reventa con HProxy (verificado en docs oficiales)

- Cabeceras: `X-API-Key`, `X-Reseller-Customer-Id` (cliente final aislado,
  `tg-<telegram_id>`), `Idempotency-Key` (obligatoria en órdenes de reventa).
- Dinero en céntimos: cotizaciones `yourCostCents` (costo negociado). El recargo se
  aplica sobre ese costo; nunca sobre un precio de reventa final (guardia por producto).
- Flujo: crédito al cliente (`PUT /customer/credit` `direction=grant`, `request_id`
  derivado del pedido) → orden como cliente (`POST /orders`) → entrega vía
  `GET /plans` + `POST /plans/{id}/generate` (per-GB) o `GET /proxies?order_id=` (per-IP).
- Errores tipificados: `402 reseller_balance_insufficient`, `402 customer_credit_insufficient`,
  `409 product_unavailable` → revisión + alerta, sin reintentos ciegos.

## Estados de pedido

`awaiting_payment → paid → provisioning → completed`, con salidas a `review` (desde
awaiting/paid/provisioning), `cancelled` (expiración o usuario), `refunded` (admin) y
`failed`. El libro contable registra: `revenue` (pago), `fee` (comisión estimada),
`cost` (cargo del proveedor al completar), `refund`/`adjustment` (compensaciones con
`reversal_of_id`).

## Conciliación (ciclo por defecto: 10 min)

1. Pagos abiertos (<48 h): re-verificación con API (`GET /invoice|/payment`).
2. Órdenes en `provisioning` >3 min: polling de `GET /orders/{id}`.
3. `awaiting_payment` mayores a `PAYMENT_EXPIRY_HOURS` → cancelados.
4. Balance del proveedor (`GET /wallet`) → alerta si bajo el umbral (sin repetir alerta
   hasta restaurarse).
5. Catálogo: sincronización si supera `catalog_auto_sync_hours`.

## Decisiones abiertas / pendientes de verificación

- **Webhooks de HProxy** (`order.fulfilled/failed/refunded`): existen según la documentación,
  pero el mecanismo de registro y firma no pudo verificarse en la fuente pública. v1 usa
  polling seguro; integrable después sin cambiar el modelo (nueva ruta en FastAPI).
- Esquemas exactos de respuesta de HProxy se guardan crudos en JSONB y se interpretan de
  forma tolerante (varios nombres de campo aceptados).
