# Lanzamiento comercial seguro — requisitos y auditoría (v1.1.1)

Este documento resume **qué falta** para abrir operaciones reales y qué
controles ya están verificados. Se redactó durante la auditoría del incidente
«NOWPayments 403 Invalid api key» (v1.1.1) y se mantiene como lista de
comprobación previa a la apertura comercial.

## 1. Causa raíz del incidente del 403 (resumen operativo)

- **Los dos entornos de NOWPayments son independientes**: sandbox
  (`api-sandbox.nowpayments.io`) y producción (`api.nowpayments.io`) tienen
  credenciales propias. La colección oficial de Postman de NOWPayments
  mantiene colecciones separadas («NOWPayments API» y «NOWPayments API
  Sandbox») y las integraciones documentadas generan la clave con un entorno
  asociado (sandbox o live) en el panel.
- La clave usada se generó en el **panel comercial (producción)**, pero el
  bot apuntaba al **entorno sandbox** (`NOWPAYMENTS_SANDBOX=true`, el valor
  por defecto del instalador para pruebas).
- Resultado: `403 Invalid api key` en `POST /invoice`. **La clave no es
  inválida**: se enviaba al entorno que no la conoce.
- **Corrección en tu `.env`**: `NOWPAYMENTS_SANDBOX=false` (la clave del panel
  comercial solo funciona contra `api.nowpayments.io`). No se ha tocado tu
  `.env`: aplícalo tú y verifica con `/admin → Mantenimiento → Probar
  credenciales (solo lectura)`.

## 2. Requisitos pendientes para abrir operaciones reales

| # | Requisito | Estado al redactar esto |
| --- | --- | --- |
| 1 | `.env`: `NOWPAYMENTS_SANDBOX=false` (clave del panel comercial ↔ entorno producción) | Pendiente de aplicar en tu VPS |
| 2 | `HPROXY_API_MODE=live` + `HPROXY_API_KEY` (aprobación de revendedor vigente y tarifa negociada) | Pendiente de la aprobación de HProxy |
| 3 | Catálogo real sincronizado y productos habilitados con recargo revisado (el sincronizador marca no disponibles los productos retirados; los nuevos llegan deshabilitados) | Pendiente del modo live |
| 4 | `PUBLIC_BASE_URL` en HTTPS con `NOWPAYMENTS_IPN_PATH_TOKEN` configurado (token aleatorio en la ruta del IPN) | Revisar en el despliegue |
| 5 | Prueba completa en sandbox: compra → pago → verificación → entrega, con factura real de sandbox | Recomendado antes del paso 6 |
| 6 | Activar `LIVE_ORDERS_ENABLED` **solo cuando 1–4 estén hechos** (la puerta comercial bloquea ventas si falta algo) | Pendiente |
| 7 | Backups probados (`scripts/backup.sh` / `restore.sh`) y `scripts/validate-pg.sh` tras el despliegue | Operación |

Nota sobre `LIVE_ORDERS_ENABLED`: desde v1.1.1, en producción la puerta
comercial impide vender si el proveedor está en modo simulado o falta la
clave de la pasarela: los precios simulados no se usan nunca en ventas
reales. En desarrollo el mismo caso solo se registra como aviso (la suite
simula el ciclo completo con mocks por diseño).

## 3. Aislamiento con el otro proyecto que comparte el IPN Secret

- El secreto IPN se usa SOLO para verificar la firma HMAC-SHA512; no se
  regenera ni se modifica (v1.1.1 no toca `NOWPAYMENTS_IPN_SECRET`).
- Un IPN con firma válida pero **factura que no existe en esta base de datos**
  (p. ej. del otro proyecto) se registra como `unknown_payment` y se ignora:
  sin cambios en pedidos, contabilidad ni notificaciones (regresión
  `test_ipn_de_proyecto_ajeno_se_ignora`).
- Cada factura se crea con la URL de IPN de este proyecto
  (`ipn_callback_url`), por lo que los eventos del otro proyecto no llegan
  aquí salvo mala configuración; si llegan, se ignoran como se describe.
- Pedidos y notificaciones de este bot (`ADMIN_IDS`) son independientes por
  base de datos y token del bot.

## 4. Auditoría de controles (estado verificado)

| Control | Mecanismo | Prueba |
| --- | --- | --- |
| Autorización admin | `AdminFilter` por rol/ID en comandos y callbacks | `test_admin_access`, `test_admin_panel_simulated` |
| Autorización de cliente | Pedidos solo visibles para su dueño (`get_for_user`) | `test_auth_isolation` |
| Prevención de abuso | Rate-limit por usuario (con toast) + anti doble-clic en callbacks | `test_busy_and_ratelimit`, `test_simulated_client` |
| Suspensión de clientes | Bloqueo de compra con motivo; notificación al reactivar/suspender | `test_simulated_client`, `test_admin_panel_simulated` |
| Límites comerciales | Pedidos abiertos, importe por operación y límite diario | `check_limits` (suite de dominio) |
| Idempotencia | Clave de idempotencia del proveedor + transiciones atómicas + dedup de webhooks | `test_order_flow`, `test_ipn`, `test_recovery` |
| Verificación de pagos | Firma HMAC + re-verificación contra la API; parciales → revisión | `test_nowpayments_signature`, `test_ipn` |
| Precios | Cotización fijada al aceptar + tolerancia de deriva + beneficio mínimo + suelo | `test_pricing` |
| Importes mínimos | Consulta `/min-amount` con moneda explícita; con «auto» decide la pasarela y un rechazo cancela el pedido sin colgarlo | `test_moneda_de_pago…`, `test_np_auth_and_env` |
| Estados de pago | `finished/confirmed/sending` → aprovisionar; `failed/expired` → cancelar; `refunded` → compensar; parcial → revisión | `test_ipn`, `apply_status` |
| Precios simulados | Puerta comercial en producción (v1.1.1) | `test_puerta_comercial_bloquea…` |
| Credenciales | Prueba read-only desde el panel; entorno siempre visible; nunca se muestran claves | `test_np_auth_and_env` |

## 5. Restricciones vigentes durante la auditoría

- `LIVE_ORDERS_ENABLED=false` y proveedores en modo simulado: **sin
  operaciones reales** hasta completar la lista del punto 2.
- `NOWPAYMENTS_IPN_SECRET` intacto (lo usa también el otro proyecto).
- `.env`, PostgreSQL, claves de cifrado y volúmenes: sin cambios.
