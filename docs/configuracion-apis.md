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

**Verificado y usado:**

| Endpoint | Uso |
| --- | --- |
| `POST /v1/invoice` | Factura en USD (`price_amount`, `price_currency=usd`, `order_id`, `ipn_callback_url`, `success_url`, `cancel_url`, `pay_currency`, `fixed_rate=true`) con header `x-api-key` |
| `GET /v1/invoice/{id}` | Estado de factura (verificación cuando aún no hay payment_id) |
| `GET /v1/payment/{id}` | Estado y montos del pago (`actually_paid`, `outcome_amount`) — fuente de verdad |
| `GET /v1/min-amount` | Importe mínimo dinámico del par `usd → cripto` antes de facturar |
| `GET /v1/merchant/crypto-currencies` | Criptos habilitadas de la cuenta (selección en el flujo) |

**IPN (algoritmo oficial verificado):** ordenar las claves del cuerpo alfabéticamente
(recursivo), serializar JSON compacto (`separators=(',',':')`, `sort_keys`), HMAC-SHA512 con
el IPN secret, comparar con el header `x-nowpayments-sig` en tiempo constante.
Implementación: `app/integrations/nowpayments/ipn.py` (+ pruebas que reproducen el
algoritmo de referencia con una implementación independiente).

**Estados de pago manejados:** `waiting`, `confirming`, `confirmed`, `sending`,
`finished` (pago acreditado → aprovisiona), `failed`, `expired` (cancela pedido),
`refunded` (asiento contable + alerta). `actually_paid` menor al esperado → **pago parcial
→ revisión humana**.

**Sandbox:** `https://api-sandbox.nowpayments.io/v1` con `NOWPAYMENTS_SANDBOX=true`
(default). Producción: cuenta real + `NOWPAYMENTS_SANDBOX=false`.

## Variables relacionadas (`.env.example`)

`HPROXY_API_KEY`, `HPROXY_API_MODE` (mock|live), `HPROXY_API_BASE_URL`,
`NOWPAYMENTS_API_KEY`, `NOWPAYMENTS_IPN_SECRET`, `NOWPAYMENTS_SANDBOX`,
`NOWPAYMENTS_IPN_PATH_TOKEN`, `PUBLIC_BASE_URL`. Sin claves → mocks (sin dinero real).

## Reglas anti doble recargo

El catálogo de reventa de HProxy expone `yourCostCents` = **costo** negociado del
revendedor. El recargo del bot se aplica sobre ese costo. Si en el futuro HProxy entregara
precios finales de reventa, el admin marca el producto con `cost_is_final_resale` y el
motor de precios omite el recargo (guardia implementada y probada).
