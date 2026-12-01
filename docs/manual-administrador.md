# Manual del administrador — HacheProxy

Acceso: `/admin` en el bot. Solo los IDs de `ADMIN_IDS` (rol `admin`) ven el panel;
cada acción queda registrada en `audit_logs`.

Navegación (v1.1): el panel se organiza por categorías (Operación / Comercio /
Clientes / Sistema), todas las pantallas tienen «‹ Panel» o «‹ Incidencias» para volver,
los flujos de entrada de valores se cancelan con «✕ Cancelar» y ningún ticket se
responde por accidente: ver un ticket no entra en modo respuesta (botón explícito).

## 📊 Dashboard

- Ingresos, costos, comisiones, beneficio bruto (ingresos − costos − comisiones) y neto
  (− devoluciones ± ajustes) para hoy, 7 y 30 días (fuente: libro contable, UTC).
- Conteo de pedidos por estado; saldo del proveedor y umbral de alerta.
- Estado del gate de aprovisionamiento real, modo del proveedor y sandbox de NOWPayments.
- Pendientes: tickets abiertos y reportes de abuso.

## 🧮 Precios

- **Recargo global** (`global_markup_percent`): inicialmente el valor de `MARKUP_PERCENT` (100).
- **Comisión estimada** (`estimated_fee_percent`): % estimado de la pasarela; alimenta el
  asiento `fee` y el control de beneficio mínimo.
- **Incluir comisiones en el precio**: modo opcional que eleva el precio a
  `base / (1 − fee%)` (redondeo hacia arriba) para absorber la comisión.
- **Beneficio mínimo aceptable** (`min_profit_cents`): si el beneficio estimado queda por
  debajo, la cotización se rechaza (y se alerta).
- **Suelo de precio** (`price_floor_cents`): precio mínimo por pedido (producto > regla > global).
- **Regla por categoría**: `categoria:porcentaje` (ej. `residential:120`) o
  `categoria:quitar`. Precedencia: producto > categoría > global > entorno.

## 🗂️ Catálogo

- **Sincronizar con HProxy**: crea/actualiza productos (estado, min/max, cantidades
  permitidas, disponibilidad). Productos nuevos llegan **deshabilitados** hasta
  aprobación explícita.
- **Paginación con total** (v1.4.0): el catálogo administra muestra
  «N productos (página X/Y)» con botones Anterior/Siguiente — antes solo se veían
  los primeros 12.
- **Precio pendiente de verificar** (v1.4.0): HProxy no publica coste alguno en
  `GET /products` (la spec no define ningún campo de coste ahí). El coste de cada
  producto se verifica contra el price door (`GET /products/{id}/price`, solo
  lectura). Un producto sin coste verificado se muestra como
  **«Precio pendiente de verificar»** (nunca $0.00) y **no es comercializable**.
- **Informe de costos** (v1.4.0, solo lectura): tabla completa con nombre,
  identificador, unidad, coste de revendedor (yourCostCents), precio público del
  proveedor (listCents), cantidades mín/máx/permitidas, disponibilidad, estado y
  variaciones por país/periodo (price-list) en los productos por dirección. Nada
  se estima: lo no verificado aparece como pendiente con su causa.
- **Verificar costes** (v1.4.0): re-verifica todos los costes contra el price door
  (también ocurre al arrancar y como máximo cada 12 h en el conciliador).
- **Retirados** (v1.4.0): un producto que el proveedor saca del listado pasa a
  estado `retired`: la fila se conserva (los pedidos históricos siguen
  referenciándola) pero desaparece del catálogo comercial y del administrativo
  ordinario. «Ver retirados» los muestra para consulta.
- Habilitar/deshabilitar productos; recargo por producto (`markup_override`,
  `quitar` para heredar). Estados del proveedor: `active` (vendible),
  `parked` (aparcado: existe, no se vende), `retired` (retirado).

## 👥 Clientes

- Últimos usuarios, estadísticas y **suspensión/reactivación** con motivo (auditada y
  notificada al usuario). Los suspendidos no pueden comprar.

## 🚨 Incidencias

- **Pedidos en revisión**: ver motivo (activación comercial, deriva de precio, saldo
  insuficiente, error de proveedor, pago parcial…). Acciones: **Reintentar
  aprovisionamiento** (misma Idempotency-Key: sin doble cobro) o **Reembolsar** (revoca el
  crédito del cliente en HProxy + asiento de devolución + aviso al cliente).
- **Awaiting_payment antiguos** (v1.4.0): pedidos pendientes de pago desde hace más de
  2 horas (residuales de pruebas). Botón **«Cancelar obsoleto»** por pedido: cancela
  solo pedidos `awaiting_payment` sin pago verificado, con auditoría. Nunca se toca
  un pedido pagado ni se borra registro financiero.
- **Tickets**: responder (llega al usuario) — quedan como `answered`.
- **Abuso**: revisar reportes, suspender al implicado y cerrar con resolución.

## 🔧 Mantenimiento

- **Probar credenciales (solo lectura)** (v1.2.0): valida la pasarela NOWPayments contra
  la ruta oficial `GET /merchant/coins` y, con clave real, **sondea también el otro
  entorno con la misma clave**: si un 403 se debe a un desajuste clave↔entorno, da la
  recomendación exacta (p. ej. «pon NOWPAYMENTS_SANDBOX=false»). El proveedor HProxy se
  comprueba con `GET /me` (comprobación canónica según su spec, con los scopes
  `buy`/`act_as_reseller_customer`) y muestra el saldo COMERCIAL consultado en vivo,
  incluso si el modo activo es mock (saldo simulado). **Sin crear facturas, pagos ni
  pedidos, y sin mostrar nunca los valores de las claves.**
- **Activar el gate LIVE (pre-vuelo)** (v1.2.0): en producción, activar
  `LIVE_ORDERS_ENABLED` exige pasar antes comprobaciones de solo lectura (pasarela
  autenticada + clave del proveedor verificada + modo live). Si algo falla, el gate NO
  se activa y se listan los bloqueos.
- **Saldo simulado vs comercial** (v1.2.0): la vista de mantenimiento etiqueta el
  balance como SIMULADO (proveedor mock) o comercial, señala el catálogo DEMO cuando el
  proveedor está simulado y muestra el entorno de NOWPayments con su URL base.

- **Monedas** (v1.4.0, solo lectura): diagnóstico con las tres fuentes oficiales —
  monedas del comercio (`GET /merchant/coins` con tu clave), monedas generales de la
  pasarela (`GET /currencies`, público) y monedas habilitadas en la tienda. Distingue
  **lista vacía real** (tu comercio NOWPayments no tiene monedas habilitadas:
  actívalas en el panel del titular, Account → Coin settings) de **error HTTP o de
  red**. El bot NUNCA cambia ajustes de la cuenta NOWPayments (compartida con otros
  proyectos): solo consulta.
- **Aprovisionamiento real ON/OFF** (`live_orders_enabled`): gate maestro comercial.
- **Sincronizar catálogo** manualmente.
- **Balance manual del proveedor** (si no hay API disponible) y **umbral de alerta**.

### Reserva de saldo (v1.4.0)

Un saldo de $3 no respalda simultáneamente varios pedidos de $3: cada factura
emitida **reserva** su coste contra el saldo del proveedor (pedidos abiertos:
`awaiting_payment`, `paid`, `processing`, `review`). Antes de emitir una factura se
comprueba `saldo − reservado ≥ coste del pedido`; si no, la venta se bloquea con
alerta al admin (sin cobrar nada). Las reservas se liberan al expirar, cancelarse o
completarse el pedido. Resto de la seguridad: el 402 del proveedor en
aprovisionamiento sigue mandando el pedido a revisión.

## 📤 Exportar / 📝 Auditoría

- CSV de pedidos (7/30 días), libro contable y pagos (30 días).
- Últimas 15 acciones registradas (actor, acción, entidad).

## Flujo de dinero (qué esperar ver)

1. Pago verificado → asiento `revenue` (+total) y `fee` (comisión estimada); pedido `paid`.
2. Aprovisionamiento OK → asiento `cost` (cargo negociado al balance) y
   `provider_transactions` (grant de crédito, order_charge).
3. Beneficio bruto = revenue − cost − fee (visible en dashboard).

## Alertas automáticas al admin

- 💰 Pedido pagado · 📦 Pedido completado (con costo) · ⏸️ Pagado sin gate (revisión)
- ⚠️ PAGO PARCIAL · 🚨 firma IPN inválida · 🚨 saldo del proveedor insuficiente
- ⚠️ deriva de precio · 🚨 error de proveedor · ✅ saldo restaurado

## Recomendaciones diarias

1. Revisar Incidencias (especialmente pagos parciales y revisiones por precio).
2. Comprobar el saldo del proveedor antes de campañas de ventas.
3. Exportar CSV semanal para contabilidad externa.
