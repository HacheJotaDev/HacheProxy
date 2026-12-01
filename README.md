# HacheProxy — v1.7.0

Bot profesional de **Telegram** para la comercialización legítima de proxies mediante un
modelo de **reventa bajo demanda** (estilo dropshipping), con proveedor **HProxy** y
pagos en criptomonedas vía **NOWPayments**.

- Versión: 1.6.7 (ver `VERSION`)
- Plataforma: Telegram (aiogram 3.x) · API interna: FastAPI
- Base de datos: PostgreSQL (SQLAlchemy async + Alembic)
- Sistema objetivo: Ubuntu 24.04 LTS · funcionamiento 24/7 con Docker Compose
- Idioma: español · Moneda comercial: USD (dinero operado en céntimos enteros)

> **Estado comercial**: la app arranca **solo con integraciones reales**
> (`HPROXY_API_MODE=live` + claves de HProxy y NOWPayments; v1.3.0). Con el
> gate comercial desactivado (`LIVE_ORDERS_ENABLED=false`, valor por defecto)
> **no se acepta ningún pago real** ni se emite factura alguna (v1.3.1). Los
> costos se verifican contra el proveedor (price door): sin coste verificado
> no hay venta («Precio pendiente de verificar», jamás $0.00 — v1.4.0) y cada
> factura reserva su coste contra el saldo disponible (un saldo no se
> compromete dos veces). Los simuladores viven únicamente en las pruebas
> automatizadas (fieles a la API real desde v1.4.0).

---

## Arquitectura en 1 minuto

```
Telegram (long polling o webhook)
        │
   Bot aiogram 3.x ── middlewares: rate limit → sesión DB → usuario
        │                                  │
        ├── Services: precios · catálogo · pedidos · pagos · libro contable
        │        │
        │        ├── HProxy API (/api/v1)   ← X-API-Key + X-Reseller-Customer-Id + Idempotency-Key
        │        └── NOWPayments API (v1)   ← x-api-key · IPN firmado HMAC-SHA512 (modelo BotUlp, v1.6.8)
        │
   FastAPI :8000 ── /health · /webhook/nowpayments · /webhook/telegram (opcional)
        │
   Conciliador (asyncio) ── re-verifica pagos, polling de órdenes, expira pendientes,
                             balance del proveedor, sincronización de catálogo
        │
   PostgreSQL 16 (12 tablas, libro contable inmutable)
```

Modelo de dinero (verificado en la documentación de HProxy):

1. El cliente paga TU precio (costo negociado × recargo) en cripto vía NOWPayments.
2. El pago se **verifica contra la API oficial** (webhook firmado con el IPN Secret + consulta
   `GET /payment/{id}` con x-api-key; el `payment_id` llega por el IPN firmado — el cliente
   elige LIBREMENTE la criptomoneda en la página de NOWPayments, flujo v1.6.5 intacto).
3. Se abona crédito al cliente final en HProxy (`PUT /customer/credit`, idempotente por `request_id`).
4. Se crea la orden como ese cliente (`POST /orders` con `Idempotency-Key`): HProxy cobra
   a tu balance la tarifa negociada y descuenta el crédito en la misma transacción.
5. Se entrega: planes per-GB (`GET /plans` + `POST /plans/{id}/generate`) o IPs dedicadas
   (`GET /proxies?order_id=`). Todo el ciclo queda en el libro contable.

---

## Menús

**Cliente (v1.5.0 — menú minimal, estilo BotUlp)**: 🛒 Comprar proxies · 📦 Mis proxies · 📋 Mis pedidos · 📞 Soporte

Nada más: sin manual, sin botones duplicados, sin pantallas intermedias innecesarias y sin información técnica. La factura de pago reproduce la interfaz de facturas alojadas de NOWPayments (Producto · Cantidad · Importe + «El pago será verificado antes de procesar tu pedido.») con la distribución de botones: 💳 Pagar ahora / 🔄 Ya pagué | 🔁 Cambiar plan / ❌ Cancelar pago / 📞 Soporte / « Volver al menú. **v1.6.0**: la factura alojada con enlace individual (POST /v1/invoice, `pay_currency` e `ipn_callback_url` opcionales según la API oficial) es el ÚNICO formato de pago: sin selector de criptomonedas dentro de Telegram (la moneda se elige en la página de NOWPayments), sin direcciones de wallet ni instrucciones de transferencia, con o sin `PUBLIC_BASE_URL`. Sin dominio público no hay IPN: el pago se descubre por consulta (`GET /v1/payment/?invoiceId=…`, parámetro oficial) al pulsar «Ya pagué» y en la conciliación periódica; con dominio público el IPN firmado sigue completando pedidos al instante. Las condiciones de uso se consultan al aceptar la cotización (y desde Soporte, junto al canal de abuso y reclamaciones); el soporte es contacto directo por Telegram (`SUPPORT_USERNAME`) sin flujo interno de tickets (los tickets históricos se conservan en la base de datos y siguen visibles en el panel).

**Administración**: exclusiva de administradores (`ADMIN_IDS`): Dashboard (Dinero · Tienda · Por atender) · Alertas (incidencias y pedidos en revisión) · Productos y precios · Clientes · interruptor de ventas directo en el dashboard (v1.8.0: sin Mantenimiento, Exportar, Auditoría ni Credenciales).

Cada pantalla tiene salida («‹ Volver» / «« Volver al menú»), todo flujo con pasos se puede cancelar, `/cancel` corta cualquier operación y el menú comercial muestra exclusivamente información verificada contra el proveedor (v1.3.0: sin datos simulados).

**v1.6.11 — todo por botones, entrega rotativa/país**: el cliente NUNCA teclea en el flujo comercial. La cantidad de compra se elige con paquetes predefinidos (GB: 1/5/10/25/50/100 · IPs: 1/2/5/10/25, acotados al rango del producto) más pasos −/+ y Mínimo/Máximo; si teclea texto, recibe una guía con el teclado re-renderizado (nada se rompe). Al generar líneas desde «Mis proxies» el cliente elige 🔄 **Rotativa** (IP variable, sin país — rotación global) o 🌍 **Por país** (rejilla de 16 países con banderas), después 🔄 **IP cambiante** o 📌 **IP fija** (sticky), y por último la cantidad (presets 1–20). El flujo es stateless: todo el contexto viaja en `callback_data`, sin sesiones que caduquen. El cuerpo enviado a `POST /plans/{id}/generate` respeta el contrato oficial: omitir `stickyMinutes` = línea rotativa, omitir `country` = rotación global (v1.6.10 y anteriores enviaban siempre `stickyMinutes=10`: las líneas «rotativas» nunca rotaban). Generar es gratis y repetible; el tráfico solo se consume al usar las líneas.

**Administrador** (`/admin` o `/updateBot`, solo `ADMIN_IDS`): 🛠 Dashboard en lenguaje llano (💰 Dinero: ganancia de hoy y del mes + pedidos en palabras · 🚦 Tienda: vendiendo/pausada, versión, saldo del proveedor y productos a la venta · 📌 Por atender: solo lo pendiente) · 🚨 Alertas (pedidos en revisión, tickets con respuestas rápidas por botones, reportes de abuso con resoluciones predefinidas, pagos obsoletos) · 🛒 Productos y precios (UN botón por producto con su precio → FICHA con costo, precio, ganancia por unidad y solo dos acciones: «💰 Cambiar precio» — editor por botones: steppers ±$1.00/±$0.50/±$0.10, presets ×2/×3/×4 y «Automático», cada toque guarda al instante — y «⏸ Pausar / ▶ Activar venta»; precio automático con editores por botones para recargo global/comisión/beneficio mínimo/suelo, y sincronización) · 👥 Clientes (suspender con MOTIVOS PREDEFINIDOS por botones / reactivar) · ▶⏸ Activar/pausar ventas (LIVE_ORDERS con pre-vuelo de solo lectura) · ♻️ Actualizar bot.

**v1.8.0 — dashboard claro + catálogo fácil + fuera credenciales**: el dashboard se reescribe en lenguaje llano (fuera el trío «Ingresos/Bruto/Neto» repetido tres veces y los tecnicismos «aprovisionamiento»/«umbral»); «Productos y precios» queda en UN botón por producto con su precio y una FICHA con solo dos acciones (cambiar precio y pausar/activar venta) — fuera el «Informe de costos», «Verificar costes» y «Ver retirados» (los costos los verifica la sincronización y el scheduler automáticamente); el botón «🔐 Credenciales» y su pantalla se eliminan (los diagnósticos los muestra el pre-vuelo de «▶ Activar ventas»); el interruptor muestra la ACCIÓN («▶ Activar ventas» / «⏸ Pausar ventas»).

**v1.7.0 — panel admin 100% por botones**: el panel ya NO pide teclear NADA. Todos los ajustes (precios, suspensión, tickets, abuso) se cambian con steppers y presets que guardan al instante y quedan en audit_logs. La única entrada de texto que queda es la recuperación del payment_id de NOWPayments (dato que solo existe en el panel externo de la pasarela: sin botón posible). Además, toda la interfaz envía los emojis como EMOJIS PREMIUM de Telegram (`<tg-emoji>` con el catálogo de `app/bot/emojis.py`; degradación elegante a emoji normal si el bot aún no tiene nombres adicionales en Fragment — el catálogo se amplía sin tocar código con `emojis_premium.json` junto al proceso).

**v1.7.0 — /updateBot**: el bot se actualiza a sí mismo desde GitHub, solo admins, todo por botones: buscar → confirmar → instalar (sustituye el código con respaldo y restauración ante fallos, instala dependencias, aplica migraciones) → reinicio automático del proceso (`os.execv`), funcionando igual en Docker y en VPS bare metal (sin git ni socket de Docker). Config opcional en `.env`: `UPDATE_REPO`, `UPDATE_BRANCH`, `GITHUB_TOKEN` (para repos privados o límites de la API). Nunca toca `.env`, base de datos ni credenciales.

---

## Inicio rápido (desarrollo)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # plantilla de variables
pytest                        # suite completa con simuladores (sin red ni dinero)
```

**v1.3.0: sin simuladores en la app.** `python -m app.main` exige
`HPROXY_API_MODE=live` con `HPROXY_API_KEY` y `NOWPAYMENTS_API_KEY` configuradas:
sin integraciones reales el arranque se niega (no hay catálogo, precios, facturas
ni saldos ficticios de respaldo). El ciclo completo se prueba sin riesgo en la
suite automatizada (`tests/conftest.py` inyecta los simuladores; nada más).

## Despliegue en VPS (Ubuntu 24.04)

```bash
sudo bash scripts/install.sh    # instala Docker si falta, crea .env, genera secretos
nano .env                       # completa credenciales
sudo bash scripts/install.sh    # build + up + migraciones
# HTTPS para webhooks: ver deploy/nginx.conf + certbot (opcional desde v1.6.9:
#   sin dominio el callback IPN entra directo por http://IP:8000 — requiere
#   API_PUBLISH_BIND=0.0.0.0 y puerto abierto en el firewall)
# Backups diarios: cron con scripts/backup.sh
```

Detalles en `docs/instalacion.md`. Consumo estimado: app ~120 MB + PostgreSQL ~200 MB
(configuración ajustada incluida en docker-compose para VPS de 1-2 GB).

---

## Despliegue con operaciones comerciales desactivadas (recomendado)

Despliegue de la versión con el negocio **cerrado**: los clientes pueden ver
catálogo y precios reales, pero no se acepta ningún pago hasta que abras
explícitamente el gate comercial.

```bash
# En el VPS, dentro del directorio de despliegue (el .env ya configurado):
sudo bash scripts/update.sh      # git pull + build + migraciones + reinicio
# No toca .env, credenciales, claves de cifrado ni volúmenes.
# v1.4.0 SÍ aplica una migración (0002: coste tri-state + estado de productos);
# la ejecuta automáticamente y es reversible (downgrade verificado).

# Verificación del arranque (saldo real + catálogo + COSTES verificados):
docker compose logs -f app      # «HProxy: cliente REAL», «Arranque verificado…»,
                                # «Arranque: costes verificados contra el price door»
curl -s http://127.0.0.1:8000/health | python3 -m json.tool

# La tienda queda en pre-activación: cualquier intento de pago se corta con
# «no se ha creado ningún pedido ni se ha cobrado nada». Nada se factura sin
# coste verificado y sin saldo disponible del proveedor (v1.4.0: con reserva
# de saldo: un saldo no se compromete dos veces).
```

### Informes de solo lectura (v1.4.0)

```bash
# Informe COMPLETO de costos comerciales (sin secretos, sin pedidos):
docker compose run --rm app python scripts/costs_report.py
#    → producto, id, unidad, yourCostCents, listCents, cantidades,
#      disponibilidad, estado y variaciones país/periodo.
docker compose run --rm app python scripts/costs_report.py --coins
#    → monedas del comercio NOWPayments + monedas generales + conclusión.
#    (si tu comercio tiene 0 monedas: habilítalas en el panel de NOWPayments,
#     Account → Coin settings — el bot nunca cambia ese ajuste)
# También desde el bot: Productos y precios → «Informe de costos».
```

## Activación a producción (cuando decidas abrir)

1. `.env` (la actualización de código nunca lo toca): `HPROXY_API_MODE=live`,
   `HPROXY_API_KEY`, `NOWPAYMENTS_API_KEY`, `NOWPAYMENTS_IPN_SECRET`
   (+ `NOWPAYMENTS_SANDBOX=false` para cobrar de verdad) y `PUBLIC_BASE_URL`
   (HTTPS vía Nginx: la vía recomendada del callback IPN por la que llega el
   `payment_id`).
   Desde v1.6.8 (modelo BotUlp) NO hay más credenciales: sin email ni
   contraseña del panel y sin moneda fija — el cliente elige libremente la
   criptomoneda en la página de NOWPayments.
   **v1.6.9 — sin dominio también hay callback automático**: si
   `PUBLIC_BASE_URL` está vacía, la IP pública de la VPS se detecta AL
   ARRANCAR y cada factura nace con el callback directo
   `http://IP:8000/webhook/nowpayments[/token]` (el mismo mecanismo de
   BotUlp). Para que NOWPayments alcance ese puerto: `API_PUBLISH_BIND=0.0.0.0`
   en `.env` y el puerto abierto en el firewall (ufw). La documentación
   oficial NO exige HTTPS para el callback (exige URL pública, sin
   autorización y ≤3000 ms); con dominio, Nginx+certbot sigue siendo lo
   recomendado. Sin esto, **primero**
   edita `.env` y **después** lanza
   `scripts/update.sh` — al arrancar con simuladores la app se niega a iniciar.
2. Arranque verificado (automático): el saldo del proveedor se re-verifica y el
   catálogo se sincroniza contra el proveedor real; lo que el proveedor no
   respalda queda fuera de venta. Los productos nuevos llegan deshabilitados:
   habilítalos en `/admin → Productos y precios`.
3. Gate comercial: `/admin → Aprovisionamiento` directo en el dashboard (pre-vuelo de
   solo lectura con tus credenciales). Solo al activarlo empiezan a aceptarse
   pagos; hasta entonces el checkout se corta antes de crear cualquier pedido.
4. Saldo de revendedor en HProxy: recárgalo desde el panel del proveedor; sin
   saldo que cubra el costo de un pedido, la venta se bloquea (con alerta al
   admin) en vez de cobrar sin poder aprovisionar.

---

## Seguridad financiera (resumen)

- Dinero **siempre** en céntimos enteros; `Decimal` para cálculos; nunca `float`.
- Transiciones de estado atómicas (`UPDATE ... WHERE status=...`): pedidos simultáneos no duplican efectos.
- IPN: firma HMAC-SHA512 oficial obligatoria + token en la ruta + deduplicación por hash.
- Credenciales de la pasarela (v1.6.8, modelo BotUlp): SOLO API Key + IPN Secret.
  El cliente NO contiene código JWT ni de pagos con moneda fija (el listado por
  factura y `POST /v1/auth` exigen credenciales del panel que esta tienda no
  almacena). Los secretos JAMÁS se registran en logs, alertas o mensajes
  (filtro de secretos activo).
- Detección (v1.6.8): el payment_id llega por el IPN firmado y se descubre por
  minería de webhook_events; la verificación y la conciliación funcionan con
  solo la API key (GET /v1/payment/{id}).
- Callback IPN (v1.6.9, modelo BotUlp): por factura (`ipn_callback_url`) con
  dominio (Nginx) o IP pública detectada al arrancar — sin dependencia del
  webhook global de la cuenta. Si NOWPayments rechaza la URL IPN (400/422),
  la factura se reintenta SIN callback y el pago queda en
  conciliación/recuperación manual (auditoría `payment.ipn_callback_rejected`).
- La máquina de estados de pagos es MONÓTONA: webhooks duplicados son no-ops y los
  eventos fuera de orden no rebobinan pedidos; `partially_paid` (parcial pendiente) va a
  revisión humana y `finished` (parcial aceptado por el comercio en el panel) concilia
  con auditoría.
- El importe y estado del pago se **re-verifican contra la API** de NOWPayments antes de aprovisionar (`GET /v1/payment/{id}`; los endpoints del cliente están verificados contra la documentación oficial).
- **Factura alojada SIEMPRE** (v1.6.0): con o sin dominio, el cliente recibe el enlace de
  NOWPayments y elige la criptomoneda en su página. Con `PUBLIC_BASE_URL` (HTTPS) o con la
  IP pública detectada automáticamente (v1.6.9, callback directo http://IP:PUERTO) el IPN
  firmado entrega el payment_id al instante; sin dominio ni IP, la factura nace sin callback
  (auditada) y el pago se detecta por minería de eventos ya recibidos o recuperación manual.
- Pagos parciales → revisión humana; nunca se entregan productos por pagos incompletos.
- Aprovisionamiento con `Idempotency-Key` estable: reintentos nunca cobran dos veces.
- v1.6.10 (ciclo comercial oficial HProxy, auditado contra docs + OpenAPI):
  `expected_amount_cents` es el `amountCents` de la cotización CON la cabecera
  del cliente (precio de PANEL) — jamás el precio de venta del bot ni el
  coste; el crédito del cliente se abona SOLO por el faltante (GET /customer)
  con request_id estable; los códigos máquina de error se leen de `body["code"]`
  (`already_applied` = éxito idempotente del mismo intento, `price_changed` =
  re-cotización + reintento limitado solo compatible, `duplicate` = clave
  versionada única); el asiento de coste usa `yourCostCents` — venta, importe
  comercial y coste viajan separados (`orders.provider_amount_cents` /
  `provider_cost_cents`) y los importes históricos jamás se reescriben.
- Deriva de precio: si el costo vigente supera la tolerancia, el pedido se detiene y pasa a revisión.
- Libro contable inmutable: correcciones solo con movimientos compensatorios auditados.
- Gate comercial `LIVE_ORDERS_ENABLED` + alertas de saldo insuficiente del proveedor.
- v1.3.1: sin factura en pre-activación (gate apagado) ni con saldo del proveedor insuficiente o no verificable: no se cobra lo que no se puede respaldar.
- v1.4.0: **reserva de saldo** — cada factura compromete su coste (pedidos abiertos); se emite solo si `saldo − reservado ≥ coste`. Importes cuantizados con Decimal (USD exacto a 2 decimales); mínimo de la pasarela comparado en USD; moneda y red identificadas sin ambigüedad (usdtbsc → «USDT (BSC (BEP20))»).
- v1.4.0: el cliente de NOWPayments usa EXCLUSIVAMENTE GET de lectura (/currencies, /merchant/coins, /min-amount) y POST de factura (/invoice, /payment): nunca toca ajustes de la cuenta compartida con otros proyectos (regresión automatizada).

Documentación completa: [`docs/`](docs/).

## Licencia

Propietaria. © 2026 HacheJotaDev.
