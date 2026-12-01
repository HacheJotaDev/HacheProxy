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

**Arquitectura v1.6.8 — modelo BotUlp definitivo (solo API Key + IPN Secret):**
el flujo de creación de facturas es el ORIGINAL v1.6.5: `POST /v1/invoice` NUNCA
envía `pay_currency` (campo OPCIONAL oficial: «If not specified, can be chosen
on the invoice_url») — el cliente recibe el enlace y elige LIBREMENTE cualquier
criptomoneda en la página de NOWPayments. El `payment_id` del pago que la página
crea llega por el **IPN firmado** (callback por factura con `PUBLIC_BASE_URL`, o
configurado a nivel de panel): es la ÚNICA vía automática de descubrimiento —
el listado `GET /v1/payment/?invoiceId=` exige un Bearer JWT con el email y la
contraseña del panel, credenciales que esta tienda NO almacena (no existen
variables para ellas). La verificación financiera es `GET /v1/payment/{id}` con
solo `x-api-key`. Desde v1.6.8 el cliente NO contiene código JWT ni de
`POST /v1/invoice-payment` (exige fijar moneda: incompatible con la elección
libre).

**Descubrimiento y recuperación (v1.6.8):** el descubrimiento MINA los
`webhook_events` con firma válida (los IPN entregados traen `payment_id`) —
sin red ni credenciales del panel; sin eventos el resultado es «no_discovery»
(«todavía no consta actividad de pago» honesto, no un error de la pasarela). El
panel añade «Adjuntar payment_id NOWPayments» (Alertas → pedido): el admin aporta
el `payment_id` desde el panel de NOWPayments, el bot lo verifica contra
`GET /v1/payment/{id}`, exige asociación con la factura/pedido local y aplica el
estado con la máquina v1.6.6 (un `finished` tras un parcial aceptado concilia el
pedido). Sin nueva factura, sin re-pago y sin editar la base de datos a mano.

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
`NOWPAYMENTS_IPN_PATH_TOKEN`, `PUBLIC_BASE_URL` (HTTPS: habilita el callback IPN
por el que llega el `payment_id`). Desde v1.6.8 NO existen
`NOWPAYMENTS_PAY_CURRENCY` ni `NOWPAYMENTS_AUTH_EMAIL`/`NOWPAYMENTS_AUTH_PASSWORD`:
sin moneda fija y sin credenciales del panel. Sin claves → mocks (sin dinero real).

## Reglas anti doble recargo

El catálogo de reventa de HProxy expone `yourCostCents` = **costo** negociado del
revendedor. El recargo del bot se aplica sobre ese costo. Si en el futuro HProxy entregara
precios finales de reventa, el admin marca el producto con `cost_is_final_resale` y el
motor de precios omite el recargo (guardia implementada y probada).
