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

- **Sincronizar con HProxy**: crea/actualiza productos (costo, min/max, disponibilidad).
  Productos nuevos llegan **deshabilitados** hasta aprobación explícita.
- Habilitar/deshabilitar productos; recargo por producto (`markup_override`,
  `quitar` para heredar). Si el proveedor retira un producto, se marca no disponible
  automáticamente.

## 👥 Clientes

- Últimos usuarios, estadísticas y **suspensión/reactivación** con motivo (auditada y
  notificada al usuario). Los suspendidos no pueden comprar.

## 🚨 Incidencias

- **Pedidos en revisión**: ver motivo (activación comercial, deriva de precio, saldo
  insuficiente, error de proveedor, pago parcial…). Acciones: **Reintentar
  aprovisionamiento** (misma Idempotency-Key: sin doble cobro) o **Reembolsar** (revoca el
  crédito del cliente en HProxy + asiento de devolución + aviso al cliente).
- **Tickets**: responder (llega al usuario) — quedan como `answered`.
- **Abuso**: revisar reportes, suspender al implicado y cerrar con resolución.

## 🔧 Mantenimiento

- **Probar credenciales (solo lectura)** (v1.1.1): valida la pasarela NOWPayments y el
  proveedor HProxy contra endpoints GET autenticados, **sin crear facturas, pagos ni
  pedidos**. Muestra el entorno configurado de NOWPayments (`sandbox` →
  `api-sandbox.nowpayments.io`, `producción` → `api.nowpayments.io`) y, ante un 401/403,
  la pista del desajuste clave↔entorno. Los valores de las claves nunca se muestran.
  Es la primera comprobación ante un «403 Invalid api key».

- **Aprovisionamiento real ON/OFF** (`live_orders_enabled`): gate maestro comercial.
- **Sincronizar catálogo** manualmente.
- **Balance manual del proveedor** (si no hay API disponible) y **umbral de alerta**.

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
