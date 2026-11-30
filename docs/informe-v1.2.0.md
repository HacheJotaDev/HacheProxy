# Informe de entrega — HacheProxy v1.2.0 (preparación para el lanzamiento comercial)

Fecha: 2026-11-30 · Reemplaza a la v1.1.1 (commit `f558678`).
Alcance: resolución definitiva de los 403/404 de NOWPayments, auditoría
exhaustiva contra la documentación oficial de ambos proveedores, operación
sin dominio, puertas comerciales y aislamiento demo/comercial.

---

## 1. Incidentes 403/404 de NOWPayments — RESUELTOS con evidencia real

Ambos errores se investigaron con **sondas reales de solo lectura** (sin
claves, sin facturas, sin compras) contra ambos hosts de NOWPayments
(`api.nowpayments.io` y `api-sandbox.nowpayments.io`), más la documentación
oficial (artículo «API and endpoint description» de nowpayments.zendesk.com y
la colección oficial de Postman):

| Sonda real (sin clave) | Respuesta | Conclusión |
| --- | --- | --- |
| `GET /v1/status` | **200 OK** (ambos hosts) | ambos entornos accesibles; el sandbox correcto es `api-sandbox.` (la forma `api.sandbox.` de un espejo NO resuelve) |
| `GET /v1/merchant/coins` | **403 INVALID_API_KEY** | endpoint EXISTE y exige clave (ruta oficial de monedas del comercio) |
| `GET /v1/merchant/crypto-currencies` | **404 «Endpoint not found»** | endpoint INEXISTENTE → **causa del 404 del botón «Probar credenciales»**; corregido a `/merchant/coins` |
| `GET /v1/invoice/{id}` | **404 «Endpoint not found»** (ambos hosts) | endpoint INEXISTENTE → el cliente lo usaba para verificar pagos; eliminado y reemplazado por `GET /payment/{payment_id}` (que sí existe: 403 sin clave) |
| `GET /v1/payment/{id}`, `GET /v1/min-amount`, `POST /v1/invoice`, `POST /v1/payment` | **403 INVALID_API_KEY** | existen y exigen clave ✓ |
| `GET /v1/currencies` | 200 (producción) | público |

**403 «Invalid api key»**: los entornos sandbox y producción son independientes
con claves propias (v1.1.1). Novedad v1.2.0: «Probar credenciales» **sondea
ambos entornos con la misma clave** (GET de solo lectura) y da la recomendación
exacta — p. ej. «la clave NO funciona contra sandbox pero SÍ contra producción:
pon `NOWPAYMENTS_SANDBOX=false`». Un 403 ya no admite ambigüedad.

**Corrección operativa que queda en tu `.env`** (no se ha tocado):
`NOWPAYMENTS_SANDBOX=false` (clave del panel comercial ↔ `api.nowpayments.io`).

## 2. Auditoría contra la documentación oficial del proveedor HProxy

Se descargó y auditó la **spec OpenAPI oficial del proveedor**
(`https://hproxy.com/api/v1/openapi.json` — «HProxy Reseller API», 126 KB) y
se verificaron las rutas con sondas reales sin clave (`GET /api/v1/products` y
`GET /api/v1/wallet` responden **401 «Provide a valid API key in the X-API-Key
header»** — exactamente la cabecera que envía el cliente).

Verificación por endpoint: **ningún endpoint del cliente está inventado**.
Todos existen en la spec (`/products`, `/products/{id}/price`, `/products/{id}/options`,
`POST /orders` con `Idempotency-Key`, `GET /orders/{id}`, `/plans`,
`/plans/{id}/generate`, `/proxies?order_id=`, `/wallet`, `/customer/credit`,
`/customer/contact`). Desalineaciones encontradas y corregidas:

| Hallazgo (spec oficial) | Corrección v1.2.0 |
| --- | --- |
| «a price quote **for a customer** uses **YOUR retail price list**» — con `X-Reseller-Customer-Id` la cotización es precio MINORISTA, no costo | La comprobación de deriva de costo consulta **sin** la cabecera (tarifa acordada del socio = costo real) |
| Respuesta de orden: `chargeCents` = cargo real al monedero | Contabilizado con preferencia sobre `amountCents` |
| `PUT /customer/credit` repetido con el mismo `request_id` → **409 `already_applied` = éxito idempotente** | Antes se interpretaba como error y el pedido iba a revisión; ahora es éxito |
| Estados públicos: `awaiting_payment|processing|completed|failed|review|refunded|cancelled|underpaid` | `underpaid` avisa sin bloquear; `review`/`refunded` van a revisión; 409 `price_changed` (nada cobrado) detiene con re-cotización; familia 402 completa; eliminado el código inventado `ip_not_allowed` |
| Campos oficiales `dataGbTotal/dataGbRemaining`, `unitPriceCents`, formas `gateway_gb|addresses`, `botShelf`, `allowedQuantities` | Parseo alineado (unidades de consumo, precio unitario, forma, estante del bot, packs) |
| `GET /me` = comprobación canónica de clave («is my key live?»), con **scopes** | Nuevo en el cliente: «Probar credenciales» lo usa y muestra los scopes (`buy`, `act_as_reseller_customer`) — requisitos del flujo de reventa |
| Códigos 402 estables: `insufficient_balance`, `key_spend_cap_reached`, `reseller_balance_insufficient`, `customer_credit_insufficient` | Mapeados en `ERROR_MAP` |

## 3. Operación comercial SIN dominio (PUBLIC_BASE_URL opcional)

Evidencia que motivó el cambio: sin dominio público no hay webhooks IPN, y sin
IPN una factura alojada **jamás** revela su `payment_id` (GET `/invoice/{id}`
no existe; el listado `GET /v1/payment/?invoiceId=` exige Bearer JWT con
email/contraseña de la cuenta, que **no se implementa por seguridad**: no
almacenamos credenciales de acceso a tu cuenta de NOWPayments).

Solución v1.2.0 (endpoint oficial): sin `PUBLIC_BASE_URL` el bot emite **pagos
directos** (`POST /v1/payment`) con moneda explícita: dirección de pago fija +
importe exacto. La respuesta trae `payment_id`, verificable con
`GET /payment/{id}` — **la conciliación funciona sin dominio**: botón
«Verificar pago», conciliador periódico y recuperación tras reinicios
(regresiones incluidas). Con dominio HTTPS: facturas alojadas + IPN firmado
como hasta ahora (el IPN además asocia el `payment_id` antes de verificar).
Requisitos HTTPS documentados en `.env.example`: solo exigidos si se
configura `PUBLIC_BASE_URL` (requisito de los webhooks de NOWPayments).

## 4. Estado de cada componente (tabla obligatoria)

Leyenda: **I** = Implementado · **S** = Verificado mediante simulación ·
**R** = Verificado mediante consultas reales de solo lectura · **P** =
Pendiente de validación comercial.

| Componente | Estado | Evidencia | Requisitos pendientes |
| --- | --- | --- | --- |
| Cliente NOWPayments: `POST /invoice` | I + R (ruta) + S | Ruta real verificada (403 sin clave = existe); tu incidente real probó el alcance del POST con clave. Ciclo completo en mock + 153 pruebas | Compra real (tu primera compra) |
| Cliente NOWPayments: `POST /payment` (directo) | I + R (ruta) + S | Ruta real verificada (403 sin clave); flujo completo sin dominio en pruebas | Compra real sin dominio |
| Cliente NOWPayments: `GET /payment/{id}`, `/min-amount`, `/merchant/coins` | I + R + S | Rutas reales verificadas (403 sin clave); usadas por verificación/diagnóstico en pruebas | — |
| ~~`GET /invoice/{id}`~~, ~~`/merchant/crypto-currencies`~~ | **Eliminados** | 404 «Endpoint not found» real en ambos hosts | — |
| «Probar credenciales» (solo lectura) | I + R + S | Sondea ambos entornos por HTTP real cuando hay clave; en pruebas se simulan ambos hosts (403/200) con recomendación exacta | Ejecútalo con tu clave real (da la recomendación de entorno) |
| Cliente HProxy (todas las rutas) | I + R + S | Spec OpenAPI oficial auditada + sondas reales (401 con exigencia de X-API-Key); 12 unidades contra esquemas oficiales exactos | Llamada real con tu clave (`GET /me` en «Probar credenciales») |
| Semántica de dinero HProxy (costo vs. minorista, `chargeCents`, `already_applied`) | I + S | Corregida según spec; unidades con respuestas oficiales exactas | Primera compra real |
| Compra → cotización → factura/pago → verificación → entrega | I + S | 153 pruebas (flujos completos, simulados) | Tu recorrido como primer cliente |
| Conciliación sin dominio + recuperación tras reinicio | I + S | Regresiones específicas (conciliador recupera pago directo sin IPN) | Reinicio real de la VPS durante un pago |
| Conciliación con IPN (con dominio) | I + S | Firma HMAC-SHA512 + re-verificación contra API; regresiones | IPN real (requiere PUBLIC_BASE_URL) |
| Aislamiento con BotUlp (IPN ajeno, pedidos, notificaciones) | I + S | IPN firmado con factura ajena → ignorado sin efectos; bases y tokens independientes | Vigilancia tras el cambio de entorno |
| Puerta comercial (precios simulados jamás en ventas reales) | I + S | Regresiones: bloqueo en producción, cotización live obligatoria, pre-vuelo del gate | Activación real del gate |
| Catálogo demo vs. comercial | I + S | Etiquetas DEMO en pantalla; `botShelf`, aparcados y retirados fuera de la venta | Catálogo real (requiere modo live) |
| Precios y precisión monetaria | I + S | Céntimos enteros + Decimal + HALF_UP; suelo de precio, beneficio mínimo, absorción de comisiones; unidades de precisión | Revisión de márgenes con catálogo real |
| Controles anti-abuso, suspensión, límites | I + S | Rate-limit, límites por operación/día, pedidos abiertos, suspensión con motivo — regresiones | Observación en producción |
| Seguridad de credenciales y datos | I + S | Claves solo en `.env`; nunca en logs/pantallas/Telegram (regresiones con clave falsa); entregas cifrables con `DATA_ENCRYPTION_KEY` | Revisar `DATA_ENCRYPTION_KEY` en producción |
| PostgreSQL / migraciones | I (sin cambios) | Esquema intacto; `scripts/update.sh` compatible; la prueba contra PostgreSQL 16 real sigue omitida sin `TEST_POSTGRES_URL` | `scripts/validate-pg.sh` en tu VPS tras actualizar |
| VPS / Docker / volúmenes | Sin cambios | No se ha tocado tu despliegue, `.env`, IPN Secret, config.local ni claves | — |

**El bot NO se declara listo para ventas.** Bloqueos pendientes (todos
operativos, no técnicos): (1) aplicar `NOWPAYMENTS_SANDBOX=false` en tu
`.env`; (2) verificar con «Probar credenciales» que la clave funciona en
producción y que la de HProxy tiene los scopes `buy` y
`act_as_reseller_customer`; (3) `HPROXY_API_MODE=live` + sincronizar el
catálogo real y revisar márgenes; (4) tu compra de validación como primer
cliente; (5) solo entonces activar `LIVE_ORDERS_ENABLED` (el pre-vuelo lo
exigirá). Hasta entonces, las operaciones reales permanecen desactivadas.

## 5. Pruebas superadas (reales)

| Validación | Resultado |
| --- | --- |
| `pytest` (suite completa) | **153 passed, 1 skipped, 0 failed** (≈10 s) |
| Pruebas de v1.1.1 | 132/132 mantenidas (3 adaptadas a la realidad de la API y al nuevo diagnóstico; ninguna eliminada) |
| Pruebas nuevas (21) | Pago directo sin dominio (flujo completo + conciliación tras reinicio), moneda obligatoria sin dominio, `botShelf`, pre-vuelo del gate (bloquea y pasa), cotización live obligatoria, pantallas demo/comercial, sondeo de ambos entornos con recomendación, 12 unidades del cliente HProxy contra esquemas oficiales (transporte simulado, sin red) y precisión monetaria |
| `pyflakes app/` | 0 avisos |
| Sin migraciones | Esquema intacto → `scripts/update.sh` compatible sin cambios |
| Coherencia de versión | `VERSION` = `pyproject.toml` = `app/__init__.py` = `1.2.0` |
| Escaneo de secretos | Ninguna clave ni `.env` en el repo; la clave falsa de las pruebas es un marcador explícito |

Omisión conocida: la prueba de migraciones contra **PostgreSQL 16 real**
(siguiendo omitida: requiere `TEST_POSTGRES_URL`; este entorno no dispone de
PostgreSQL/Docker/root). Mitigada: cero migraciones en esta versión +
`scripts/validate-pg.sh` para tu VPS.

## 6. Restricciones y límites conocidos

1. **Sin dominio no hay IPN**: los pagos directos se concilian por consulta
   (botón + conciliador cada `RECONCILE_INTERVAL_MINUTES`); una factura
   alojada creada sin dominio no se había dado nunca (el bot no lo permite).
2. **El listado de pagos por factura** (`GET /v1/payment/?invoiceId=`) exige
   Bearer JWT (email/contraseña de la cuenta de NOWPayments): no se implementa
   deliberadamente por seguridad; la operación sin dominio usa pagos directos.
3. La verificación «Probar credenciales» del proveedor HProxy con tu clave
   real la ejecutas tú desde el bot (solo lectura): este entorno no tiene
   acceso a tu VPS ni a tus claves, y no las ha pedido.
4. `allowedQuantities` (packs fijos) se refleja en mín/máx; si un producto
   real solo vende en packs discretos, el selector debe respetarlos (el
   proveedor rechazaría cantidades inválidas con 400/409 y el pedido no se
   cobra). Pendiente de revisión con catálogo real.
5. El techo de movimiento de crédito de HProxy no está publicado en la spec:
   se mantiene un tope interno conservador de $5,000/movimiento.

## 7. Archivos modificados (resumen)

**Integraciones**: `app/integrations/nowpayments/client.py` (ruta oficial
`/merchant/coins`, `create_payment` directo, `probe_auth`, eliminado
`get_invoice` fantasma), `mock.py` (fiel a la API real + `settle_payment`),
`app/integrations/hproxy/client.py` (`get_me`, `chargeCents`,
`dataGb*`, formas oficiales, `already_applied` idempotente, 402/409 oficiales,
`unitPriceCents`), `schemas.py` (`MeInfo`, `ProviderPriceChanged`,
`bot_shelf`, `allowed_quantities`), `mock.py` (botShelf + get_me).

**Servicios**: `payments.py` (pagos directos sin dominio, IPN asocia
`payment_id`, sondeo de ambos entornos, `CurrencyRequiredError`),
`orders.py` (deriva contra costo de socio, cotización live obligatoria,
estados públicos), `catalog.py` (botShelf).

**Bot**: `purchase.py` (moneda obligatoria sin dominio, `sin_payment_id`,
banner DEMO), `admin_ops.py` («Probar credenciales» corregido + pre-vuelo del
gate + etiquetas simulado/comercial), `keyboards.py` (teclado sin «auto» sin
dominio), `utils.py` (bloque de pago directo con dirección), `texts.py`,
`config.py` (PUBLIC_BASE_URL opcional + avisos).

**Pruebas**: `tests/integration/test_np_direct_and_hproxy.py` (nuevo, 10),
`tests/unit/test_hproxy_client_official.py` (nuevo, 12), actualizaciones en
`test_np_auth_and_env.py` (sondeo + diagnósticos), `test_ipn.py`,
`test_recovery.py` (a la realidad de la API), `conftest.py` (despliegue con
dominio por defecto).

**Docs/config**: `VERSION`, `app/__init__.py`, `pyproject.toml` (1.2.0),
`CHANGELOG.md`, `README.md`, `docs/manual-administrador.md`,
`docs/lanzamiento-comercial.md`, `docs/informe-v1.2.0.md`, `.env.example`.

**Sin cambios**: `.env`, `config.local`, `NOWPAYMENTS_IPN_SECRET`, `alembic/`,
`scripts/update.sh`, `docker-compose.yml`, `Dockerfile`, `deploy/`,
PostgreSQL, claves de cifrado y volúmenes.
