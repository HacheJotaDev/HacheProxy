# Lanzamiento comercial seguro — requisitos y auditoría (v1.2.0)

Este documento resume **qué falta** para abrir operaciones reales y qué
controles ya están verificados. Actualizado en v1.2.0 tras la auditoría
integral contra la documentación oficial de ambos proveedores.

## 1. Incidentes del 403/404 de NOWPayments (resumen operativo, v1.2.0)

- **403 «Invalid api key»** — desajuste clave↔entorno: sandbox
  (`api-sandbox.nowpayments.io`) y producción (`api.nowpayments.io`) son
  entornos SEPARADOS con credenciales propias (colecciones oficiales de
  Postman separadas; la clave se genera asociada a un entorno). La clave del
  panel comercial enviada al sandbox responde 403 aunque sea válida.
  **Corrección en tu `.env`**: `NOWPAYMENTS_SANDBOX=false`. El botón
  «Probar credenciales» ahora SONDEA AMBOS ENTORNOS con la misma clave y da
  la recomendación exacta.
- **404 «Endpoint not found»** — rutas inexistentes (verificado con sondas
  reales de solo lectura contra ambos hosts, 2026-11-30):
  - `GET /v1/merchant/crypto-currencies` NO existe → corregido a la ruta
    oficial **`GET /v1/merchant/coins`** (era el 404 del botón «Probar
    credenciales»).
  - `GET /v1/invoice/{id}` NO existe → eliminado. El estado de una factura
    alojada solo se conoce por IPN (payment_id) o por `GET /v1/payment/{id}`.
    Ahora el IPN asocia el `payment_id` al pago y la verificación usa
    exclusivamente `GET /v1/payment/{id}` (endpoint real).

## 2. Requisitos pendientes para abrir operaciones reales

| # | Requisito | Estado al redactar esto |
| --- | --- | --- |
| 1 | `.env`: `NOWPAYMENTS_SANDBOX=false` (clave del panel comercial ↔ entorno producción) | Pendiente de aplicar en tu VPS |
| 2 | `HPROXY_API_MODE=live` (con tu `HPROXY_API_KEY` ya configurada) + verificación de scopes `buy` y `act_as_reseller_customer` con «Probar credenciales» | Pendiente: probar con el botón (solo lectura) |
| 3 | Catálogo real sincronizado en modo live y productos habilitados con recargo revisado (productos `botShelf=false` y aparcados quedan fuera automáticamente) | Pendiente del modo live |
| 4 | `PUBLIC_BASE_URL` en HTTPS **(ahora OPCIONAL)**: sin dominio el bot emite pagos directos conciliables por consulta; con dominio, facturas alojadas + IPN firmado | Decisión tuya: sin dominio funciona |
| 5 | Prueba completa con tu clave real: compra → pago → verificación → entrega (en sandbox o con importe mínimo en producción) | Recomendado antes del paso 6 |
| 6 | Activar `LIVE_ORDERS_ENABLED` **solo cuando 1–3 estén hechos** (en producción, activar el gate exige pasar el pre-vuelo de solo lectura: pasarela autenticada + proveedor verificado + modo live) | Pendiente |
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
| Idempotencia | Idempotency-Key oficial + `request_id` del crédito (409 `already_applied` = éxito) + transiciones atómicas + dedup de webhooks | `test_order_flow`, `test_ipn`, `test_recovery`, `test_hproxy_client_official` |
| Verificación de pagos | Firma HMAC + re-verificación contra la API (`GET /payment/{id}`); parciales → revisión | `test_nowpayments_signature`, `test_ipn` |
| Precios | Cotización fijada al aceptar + tolerancia de deriva contra el COSTO de socio (sin cabecera de cliente) + beneficio mínimo + suelo | `test_pricing`, `test_hproxy_client_official` |
| Importes mínimos | Consulta `/min-amount` con moneda explícita; sin dominio, la moneda es obligatoria (pago directo) | `test_moneda_de_pago…`, `test_np_direct_and_hproxy` |
| Estados de pago | `finished/confirmed/sending` → aprovisionar; `failed/expired` → cancelar; `refunded` → compensar; parcial → revisión; vocabulario público de HProxy (`underpaid/review/refunded`) gestionado | `test_ipn`, `apply_status` |
| Precios simulados | Puerta comercial en producción (v1.1.1) + cotización live OBLIGATORIA en modo live: sin caída a costos sincronizados (v1.2.0) | `test_puerta_comercial_bloquea…`, `test_cotizacion_live_obligatoria…` |
| Productos demo/comerciales | Catálogo demo etiquetado en pantalla; `botShelf` oficial fuera de la venta; nuevos productos deshabilitados por defecto; retirados → no disponibles | `test_pantallas_distinquen_demo…`, `test_producto_fuera_del_estante…` |
| Credenciales | Prueba read-only desde el panel (ruta oficial `/merchant/coins` + sondeo de ambos entornos + `GET /me` con scopes); entorno siempre visible; nunca se muestran claves | `test_np_auth_and_env`, `test_np_direct_and_hproxy` |
| Pre-vuelo comercial | Activar `LIVE_ORDERS_ENABLED` en producción exige: pasarela autenticada + proveedor verificado en vivo + modo live (todo solo lectura) | `test_toggle_live_prevuelo…` |
| Conciliación sin dominio | Pagos directos con `payment_id` consultable; conciliador los recupera tras reinicios sin IPN | `test_pago_directo_…` |

## 5. Auditoría contra la documentación oficial (v1.2.0)

- **HProxy**: spec OpenAPI oficial (`https://hproxy.com/api/v1/openapi.json`,
  «HProxy Reseller API») descargada y auditada endpoint a endpoint. Todos los
  endpoints usados por el cliente existen y los esquemas se alinearon a los
  campos oficiales (`chargeCents`, `dataGbTotal/dataGbRemaining`,
  `unitPriceCents`, formas `gateway_gb|addresses`, `botShelf`,
  `allowedQuantities`, estados públicos, códigos 402/409 estables).
  **Semántica monetaria confirmada**: la cotización SIN `X-Reseller-Customer-Id`
  es la tarifa acordada del socio (NUESTRO costo); CON la cabecera es NUESTRA
  lista minorista. La comprobación de deriva de costo se hace ahora sin la
  cabecera (antes comparaba contra el precio minorista).
- **NOWPayments**: artículo oficial «API and endpoint description»
  (nowpayments.zendesk.com) + colección oficial de Postman. Rutas verificadas
  con sondas reales de solo lectura: `POST /invoice`, `POST /payment`,
  `GET /payment/{id}`, `GET /min-amount`, `GET /merchant/coins` existen;
  `GET /invoice/{id}` y `GET /merchant/crypto-currencies` NO existen (404).
  `GET /v1/payment/?invoiceId=` requiere Bearer JWT (email/contraseña de la
  cuenta), que NO se implementa deliberadamente: no se almacenan credenciales
  de acceso a la cuenta de NOWPayments.

## 6. Restricciones vigentes durante la auditoría

- `LIVE_ORDERS_ENABLED=false` y proveedores en modo simulado: **sin
  operaciones reales** hasta completar la lista del punto 2.
- `NOWPAYMENTS_IPN_SECRET` intacto (lo usa también el otro proyecto).
- `.env`, PostgreSQL, claves de cifrado y volúmenes: sin cambios.


---

## 7. Verificaciones pendientes del titular (v1.4.0 — corrección integral)

Las pruebas automatizadas (189) usan simuladores fieles a la API real; NO son
una integración comercial verificada. Antes de abrir el gate, verifica EN TU
CUENTA (todo de solo lectura, sin pedidos):

1. **Tabla de costos real**: en el VPS, `docker compose run --rm app python
   scripts/costs_report.py` (o en el bot: Catálogo → «Informe de costos»).
   Contrastar `yourCostCents` con lo negociado (referencias del socio:
   $0.40/GB Residential Lite, $1.10/GB Residential Premium). Ningún coste
   debe aparecer como $0.00: si no hay price door para un producto se
   muestra «pendiente de verificar» y no se vende.
2. **Monedas de NOWPayments**: `scripts/costs_report.py --coins` (o
   Mantenimiento → Monedas). Si el comercio tiene **0 monedas** habilitadas,
   hay que activarlas en el panel de NOWPayments con la cuenta del titular
   (Account → Coin settings). El bot NUNCA cambia ese ajuste (la cuenta se
   comparte con otros proyectos): solo lee.
3. **Saldo y reserva**: con $3 de saldo, los pedidos cuyo coste comprometido
   (incluidos pedidos abiertos) supere lo disponible se bloquean sin cobro.
   Recargar el balance antes de abrir el gate para el volumen previsto.
4. **Pedidos antiguos**: Incidencias muestra los awaiting_payment de más de
   2 h con «Cancelar obsoleto» (auditado; solo pedidos sin pago verificado).
