# Configuración de las APIs (HProxy y NOWPayments)

Estado de la investigación (2026-11-30), fuentes citadas. Principio del proyecto:
**nada inventado**; lo no verificable queda marcado y deshabilitado.

## HProxy (proveedor)

Fuente: https://hproxy.com/docs, https://hproxy.com/docs/proxy-api,
https://hproxy.com/docs/proxy-api/reseller, https://hproxy.com/docs/proxy-api/products,
https://hproxy.com/docs/proxy-api/orders, https://hproxy.com/proxies-for-resellers.

**Verificado y usado por el bot:**

| Endpoint | Uso |
| --- | --- |
| `GET /api/v1/products` | Sincronización del catálogo (costo = `yourCostCents`, tarifa negociada) |
| `GET /api/v1/products/{id}/price?quantity=N[&country=&period_days=]` | Cotización vigente al comprar y al aprovisionar (control de deriva) |
| `GET /api/v1/products/{id}/options` | Países/periodos para productos por IP |
| `POST /api/v1/orders` | Crear orden `{product_id, quantity[, fulfillment_meta][, expected_amount_cents]}`; `Idempotency-Key` obligatoria en clave de reventa; `X-Reseller-Customer-Id` para actuar como cliente final |
| `GET /api/v1/orders/{id}` | Estado (polling hasta `completed`) |
| `GET /api/v1/plans` · `POST /api/v1/plans/{id}/generate` | Planes per-GB y generación de líneas `{count, country, stickyMinutes}` |
| `GET /api/v1/proxies?order_id=` | IPs dedicadas con credenciales |
| `GET /api/v1/wallet` | Balance del revendedor `{balanceCents}` (alertas de saldo) |
| `PUT /api/v1/customer/credit` | Crédito del cliente final `{amount_cents, direction: grant/revoke, request_id, note}` — idempotente por `request_id` (409 `already_applied`) |
| `PUT /api/v1/customer/contact` | Etiqueta del cliente (`label`) |

Autenticación: `X-API-Key: hpx_…` (clave de revendedor con scope `act_as_reseller_customer`,
creada en el dashboard de negocio → Storefront → API access). El ID de cliente es libre
(≤64 chars) y el bot usa `tg-<telegram_id>`.

Errores contemplados: `402 reseller_balance_insufficient`, `402 customer_credit_insufficient`,
`409 product_unavailable`, `400 unknown_field`, `403 ip_not_allowed`. La orden acepta solo
5 campos; cualquier campo extra es rechazado (el bot envía exactamente el formato documentado).

**Por verificar (deshabilitado en v1):** registro y firma de los webhooks
`order.fulfilled/order.failed/order.refunded`. El mecanismo se sustituye por polling de
`GET /orders/{id}` en el conciliador, sin pérdida de garantías.

**Requisito comercial:** el acceso de revendedor se otorga tras solicitud y aprobación
("Reseller in your dashboard"). HProxy permite explícitamente pasarelas propias incluyendo
**NOWPayments** para cobrar a tus clientes (https://hproxy.com/proxies-for-resellers).

## NOWPayments (pagos)

Fuentes: https://nowpayments.io/api, referencia Postman oficial
(https://documenter.getpostman.com/view/7907941/2s93JusNJt) y artículo oficial de IPN
(https://nowpayments.zendesk.com/hc/en-us/articles/21395546303389-IPN-and-how-to-setup).

**Verificado y usado (v1.6.7):**

| Endpoint | Uso |
| --- | --- |
| `POST /v1/invoice` | Factura en USD (`price_amount`, `price_currency=usd`, `order_id`, `ipn_callback_url`, `success_url`, `cancel_url`, `pay_currency` opcional) con header `x-api-key` |
| `POST /v1/invoice-payment` | **v1.6.7** — «Create payment by invoice» (endpoint OFICIAL de la colección Postman, solo `x-api-key`): crea el pago DE la factura con la moneda fijada (`iid`, `pay_currency`) y devuelve el `payment_id` DESDE LA CREACIÓN |
| `GET /v1/payment/{id}` | Estado y montos del pago (`actually_paid`, `outcome_amount`) — fuente de verdad; SOLO `x-api-key` |
| `GET /v1/payment/?invoiceId=…` | Listado de pagos por factura (descubrimiento de respaldo) — exige `x-api-key` + Bearer JWT (OPCIONAL desde v1.6.7) |
| `GET /v1/min-amount` | Importe mínimo dinámico del par `usd → cripto` antes de facturar |
| `GET /v1/merchant/coins` | Criptos habilitadas de la cuenta (sondeo de solo lectura; `/merchant/crypto-currencies` NO existe: 404 verificado) |

**Verificado contra la API real (sondas de solo lectura):** `GET /v1/invoice/{id}` NO
existe (404 en ambos entornos, v1.2.0): el estado de una factura se conoce por IPN
(payment_id) o por consulta del pago. `fixed_rate` NO es un campo de Create Invoice
ni de Create Payment (400 «fixed_rate is not allowed», v1.6.1).

**IPN (algoritmo oficial verificado):** ordenar las claves del cuerpo alfabéticamente
(recursivo), serializar JSON compacto (`separators=(',',':')`, `sort_keys`), HMAC-SHA512 con
el IPN secret, comparar con el header `x-nowpayments-sig` en tiempo constante.
Implementación: `app/integrations/nowpayments/ipn.py` (+ pruebas que reproducen el
algoritmo de referencia con una implementación independiente).

**Arquitectura v1.6.7 — sin email ni contraseña del panel (como BotUlp):** con
`NOWPAYMENTS_PAY_CURRENCY` configurado (p. ej. `ltc`), cada factura se completa con
`POST /v1/invoice-payment` (solo API key) y el `payment_id` queda guardado desde la
creación: «Ya pagué», el conciliador y la verificación del IPN funcionan con
`GET /v1/payment/{payment_id}` usando ÚNICAMENTE la `x-api-key`. La experiencia en
Telegram no cambia (misma factura alojada y botón «Pagar ahora»); si el pago no se
pudiera crear (p. ej. moneda bajo el mínimo), la factura degrada al modo compatible
(v1.6.0) sin bloquear la compra.

**JWT (OPCIONAL desde v1.6.7):** `GET /v1/payment/` exige x-api-key **Y** un Bearer
JWT que se obtiene de `POST /v1/auth` con el email y la contraseña de la cuenta del
panel (`NOWPAYMENTS_AUTH_EMAIL` / `NOWPAYMENTS_AUTH_PASSWORD`). El JWT caduca
~5 minutos (documentación oficial); el cliente lo cachea en memoria, lo reutiliza
mientras sea válido, lo renueva por expiración (claim `exp`, margen 30 s, fallback
4 min — criterio del SDK oficial) y ante un 401 lo renueva y reintenta UNA vez,
serializando las autenticaciones simultáneas. Los valores NUNCA se registran en
logs ni se exponen en mensajes. Estas credenciales SOLO alimentan el respaldo de
descubrimiento: sin ellas (y sin eventos IPN firmados que minar) una factura sin
payment_id conocido no puede descubrirse por listado — el aviso de arranque
recomienda `NOWPAYMENTS_PAY_CURRENCY` para no depender del JWT.

**Recuperación de facturas históricas (v1.6.7):** el descubrimiento mina primero los
`webhook_events` con firma válida (los IPN entregados traen `payment_id`) y, si hay
credenciales JWT (opcional), usa el listado oficial; el panel añade «Adjuntar
payment_id NOWPayments» (Alertas → pedido): el admin aporta el `payment_id` desde
el panel de NOWPayments, el bot lo verifica contra `GET /v1/payment/{id}`, exige
asociación con la factura/pedido local y aplica el estado con la máquina v1.6.6
(un `finished` tras un parcial aceptado concilia el pedido). Sin nueva factura, sin
re-pago y sin editar la base de datos a mano.

**Estados de pago manejados:** `waiting`, `confirming`, `confirmed`, `sending`,
`finished` (factura cerrada: pago ACEPTADO, total o parcial → aprovisiona),
`failed`, `expired` (cancela pedido), `refunded` (asiento contable + alerta).
`partially_paid` = parcial PENDIENTE (decisión del comercio sin tomar) → revisión
humana; si el comercio ACEPTA el parcial en el panel, NOWPayments cierra la
factura como `finished` y el pedido se reconcilia automáticamente (v1.6.6).
La máquina de estados es MONÓTONA: los eventos reordenados/duplicados no
rebobinan un estado más avanzado.

**Sandbox:** `https://api-sandbox.nowpayments.io/v1` con `NOWPAYMENTS_SANDBOX=true`
(default). Producción: cuenta real + `NOWPAYMENTS_SANDBOX=false`.

## Variables relacionadas (`.env.example`)

`HPROXY_API_KEY`, `HPROXY_API_MODE` (mock|live), `HPROXY_API_BASE_URL`,
`NOWPAYMENTS_API_KEY`, `NOWPAYMENTS_IPN_SECRET`, `NOWPAYMENTS_SANDBOX`,
`NOWPAYMENTS_PAY_CURRENCY` (v1.6.7: moneda fija — crea el pago desde la factura
con solo la API key), `NOWPAYMENTS_IPN_PATH_TOKEN`, `NOWPAYMENTS_AUTH_EMAIL`,
`NOWPAYMENTS_AUTH_PASSWORD` (OPCIONALES desde v1.6.7: credenciales del panel para
el JWT de respaldo `GET /v1/payment/`), `PUBLIC_BASE_URL`. Sin claves → mocks
(sin dinero real).

## Reglas anti doble recargo

El catálogo de reventa de HProxy expone `yourCostCents` = **costo** negociado del
revendedor. El recargo del bot se aplica sobre ese costo. Si en el futuro HProxy entregara
precios finales de reventa, el admin marca el producto con `cost_is_final_resale` y el
motor de precios omite el recargo (guardia implementada y probada).
