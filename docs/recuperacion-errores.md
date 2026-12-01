# Recuperación ante errores — HJ Proxy Store

Guía de incidentes financieros y operativos. Principio: **ninguna operación financiera de
resultado desconocido se repite automáticamente**; primero se consulta el estado, luego se
decide (con registro en auditoría).

## 1. El bot se reinició durante operaciones pendientes

- Pedidos en `awaiting_payment`: permanecen en DB; el conciliador re-verifica las facturas
  abiertas contra la API de NOWPayments (hasta 48 h) y las completa o cancela.
- Pedidos en `provisioning`: el conciliador consulta `GET /orders/{id}` cada ciclo.
- Facturas sin IPN entregado: se recuperan por polling.
- FSM de Telegram en memoria: una conversación interrumpida se vuelve a empezar; ningún
  dato financiero vive en la FSM (todo en DB).

## 2. Webhook duplicado o reenviado

Hash del cuerpo → índice único en `webhook_events`: la segunda entrega responde `duplicate`
y no produce efectos. Reintentos del conciliador sobre pagos finales: `already_final`.

## 3. Dos solicitudes simultáneas sobre un pedido

Transiciones atómicas por estado (`UPDATE … WHERE status=…`): solo un proceso marca
`paid`/`completed` y registra asientos. Probado explícitamente (webhook + verificación
manual compitiendo).

## 4. Cambio de precio entre cotización y compra

Al aprovisionar se re-cotiza contra el proveedor. Si el costo vigente supera
`cost_quote × (1 + PRICE_DRIFT_TOLERANCE_PERCENT)` (0 por defecto: cualquier subida), el
pedido pasa a `review` y el admin decide (reintento si acepta el nuevo costo, o reembolso
que revoca el crédito del cliente en HProxy).

v1.6.10 (contratos oficiales): un 409 `price_changed` de POST /orders (nada
cobrado, nada creado) se gestiona SOLO: re-cotización autoritativa CON la
cabecera del cliente (`amountCents`), revalidación de la política comercial y
reintento LIMITADO (máx. 2 correcciones por pasada) únicamente si el nuevo
importe es compatible con lo ya pagado (importe ≤ pagado y margen según
política). Si el importe sube por encima de lo abonado, se completa el
faltante con un movimiento nuevo y versionado (`grant-{number}-pN`); si el
nuevo importe/coste incumple la política, el pedido va a revisión humana con
las cifras exactas. El precio pagado por el cliente NUNCA se modifica ni se
le exige otro pago.

## 5. Saldo insuficiente del proveedor (402 reseller_balance_insufficient)

El pedido pasa a revisión con alerta explícita al admin. Acción: recargar el balance en
HProxy y usar «Reintentar aprovisionamiento» (misma Idempotency-Key → sin doble cobro).
El conciliador también alerta al cruzar el umbral de saldo y al restaurarse.
v1.6.10 distingue además `402 customer_credit_insufficient` (crédito del
CLIENTE final corto): revisión con diagnóstico de GET /customer (crédito,
importe necesario y faltante); el pago original verificado no se toca y jamás
se pide otro pago — continúa desde la etapa pendiente con el abono idempotente.

## 6. Fallo o resultado incierto al crear la orden en HProxy

- Fallo claro (p. ej. 500 con orden no creada): revisión + reintento manual del admin.
- Resultado incierto (timeout tras el intento): revisión; el reintento usa la **misma
  Idempotency-Key**, por lo que el proveedor devuelve la orden original en vez de crear
  otra (probado). Si la orden del proveedor sigue en proceso, el pedido queda en
  `provisioning` y el polling lo completa.

## 7. Pago parcial

Se registró menos de lo esperado → pedido en revisión + asiento `adjustment` (parcial) +
alertas a admin y cliente. Resolución manual: reembolso (admin) o aceptación. **Nunca se
entrega producto por un pago incompleto.**

## 8. Pedido reembolsado por NOWPayments

Asiento `refund` + alerta. Si había entrega, el admin evalúa revocar el crédito del
cliente en HProxy («Reembolsar» desde Incidencias).

## 9. Fallo de entrega (plan/proxies no disponibles)

El pedido queda `completed` con `pending_delivery` y alerta; desde «Mis productos» el
cliente reintenta o el admin verifica la orden en el proveedor.

## 10. Errores de base de datos / conexión

- Sesiones por operación con rollback en error; el handler reporta error genérico al
  usuario y registra la traza en JSON.
- El IPN responde 200 con `{"status":"error"}` para que NOWPayments reintente más tarde
  sin perder el evento (queda registrado).

## 11. La API del proveedor o la pasarela están caídas

Compras: la cotización en vivo falla → se usa el costo sincronizado (aviso en log).
Aprovisionamiento: sin verificación de costo posible → revisión. Conciliación: reintenta
en el siguiente ciclo.

## 12. Procedimiento de restauración completa

1. `docker compose stop app`
2. `bash scripts/restore.sh <backup.sql.gz>` (pide escribir RESTAURAR)
3. `alembic upgrade head` (incluido en el script) + `docker compose up -d`
4. Verificar `/health` y una cotización de prueba en el bot.

## 13. Reembolsos en NOWPayments

v1 registra y traza el reembolso, pero la **ejecución** del reembolso en NOWPayments es
manual (desde el panel de NOWPayments) — así se evitan movimientos automáticos de dinero
con resultado incierto. Queda documentado como mejora futura (API de payouts).

## 14. Recuperación de pedidos antiguos en revisión por errores de aprovisionamiento (v1.6.10)

Los pedidos pagados y verificados que quedaron en `review` por los errores de
v1.6.9 (409 price_changed por `expected_amount_cents` equivocado, 409
already_applied del crédito tratado como fallo) se recuperan SIN nuevo pago,
SIN factura nueva y SIN tocar la base de datos a mano:

**Procedimiento desde Telegram (admin):**
1. `/admin` → **Incidencias** → localizar el pedido (p. ej. `HJ-20261201-4A99`).
   La vista muestra: total de venta (histórico), importe comercial/coste de
   HProxy si ya se aprovisionó, la orden remota y su estado, y el motivo.
2. Pulsar **«🔁 Reintentar aprovisionamiento»**. El flujo v1.6.10:
   - re-cotiza el coste (yourCostCents) y el importe comercial (amountCents
     con la cabecera del cliente);
   - revalida la política comercial (importe ≤ pagado + margen);
   - lee el crédito real del cliente (GET /customer) y abona SOLO el faltante
     con el request_id estable `grant-{número}` (si el abono histórico ya
     cubre, lo reconoce y NO duplica el movimiento aunque el proveedor
     responda 409 already_applied);
   - crea la orden con la MISMA Idempotency-Key y el `expected_amount_cents`
     oficial (convergencia: si la orden remota ya existía, se reutiliza).
3. El pedido pasa a `provisioning` y se completa con la entrega habitual; el
   pago original y todos los importes históricos quedan intactos y cada paso
   queda en auditoría (`order.admin_retry`, `provider.credit_grant`,
   `provider.credit_skipped_residual`, `order.provisioning_started`).
4. Si el reintento vuelve a detenerse (p. ej. saldo del revendedor
   insuficiente), el motivo nuevo es preciso y el pedido sigue recuperable
   repitiendo el paso 2 tras resolver la causa.

El conciliador complementa esto: los pedidos en `provisioning` demorados se
pollean contra GET /orders/{id} cada ciclo y completan solos cuando el
proveedor termina la orden.
