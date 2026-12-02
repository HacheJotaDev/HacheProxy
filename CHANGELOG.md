# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).

## [1.8.4] — 2026-12-02

**Marca blanca: el bot habla como VENDEDOR OFICIAL**, tras el reporte del
propietario con el episodio real de un cobro bloqueado: «mejóralo, que no
se note que el bot es un revendedor de proxies… hazlo como si fuera
vendedor oficial». Nada — ni pantalla, ni notificación, ni ficha — puede
delatar que hay un upstream detrás de la tienda.

### Cambiado
- **Textos de fallo de pago (cliente):** fuera «pasarela de pagos», «el
  administrador fue avisado con la causa exacta» y «el proveedor detecta
  la transacción». El cliente recibe lenguaje de tienda oficial («No
  hemos podido iniciar tu pago», «El pago no está disponible en este
  momento», «se detecte tu transacción en la red»), siempre con la
  garantía «no se ha cobrado nada» y la salida natural al contacto.
- **Fichas de pedido:** `fmt_order` ya NO imprime `review_reason` ni
  `failure_reason` — podían contener literalmente «Saldo del proveedor
  insuficiente (402 reseller_balance_insufficient)». El cliente ve el
  estado limpio y, si el pedido está en revisión, UNA línea amable («Tu
  caso está siendo revisado por el equipo»). El motivo completo sigue
  vivo en la base de datos y en el panel del administrador.
- **Entrega:** fuera el identificador de plan del upstream y el volcado
  crudo `<pre>` de formatos inesperados; ahora, texto de tienda con
  salida a contacto. Las líneas siguen viajando en su propio `<code>`
  copiable (v1.8.3 intacto).
- **Cotización:** la nota interna del motor de precios
  (`precio_ajustado_al_suelo`) se muestra traducida («Precio promocional
  aplicado»); notas internas sin traducción NO se muestran.
- **Alertas al titular (notificador):** todo el canal de alertas habla el
  idioma de una tienda oficial, conservando cada número operativo:
  «⛔ VENTA EN PAUSA TEMPORALMENTE: stock operativo insuficiente…» en vez
  de «el saldo del proveedor no cubre…», «procesador de pagos» en vez de
  marcas de terceros, «stock operativo / aprovisionamiento / reposición»
  en vez de «proveedor» (dashboard incluido: «Stock operativo»).
- **Generación de líneas:** si el aprovisionamiento falla, el cliente ve
  «Tus proxies están a salvo: inténtalo de nuevo en unos minutos» (sin
  la excepción cruda); la causa exacta llega al administrador.
- **Estados de pago crudos traducidos al cliente** («quedó expirado /
  fallido» en vez del estado en inglés de la pasarela).

### Añadido
- **Guard de marca blanca (`tests/unit/test_v184_white_label.py`):**
  barrido AST de TODAS las llamadas al notificador (admin_alert,
  user_message y admin_detail) en payments, orders, scheduler,
  error_handling, purchase y products — ninguna cadena literal puede
  contener «proveedor», «pasarela», «NOWPayments», «HProxy», «reseller»
  ni «saldo» (solo se toleran nombres de variables de configuración en
  MAYÚSCULAS_CON_GUIONES). Además: textos del cliente, respuestas canned
  de soporte/suspensión, ficha de pedido, cotización y entrega quedan
  auditados contra la misma lista prohibida.

## [1.8.3] — 2026-12-02

**Panel que cuadra + proxy copiable con `<code>` + 🛡 premium (ID nuevo)
en vez de 📦**, tras el reporte del propietario: «Si te das cuenta no
cuadra, si solo han hecho un pedido de 1 USD»; «cuando genera la proxy
usa `<code>` con parse_mode HTML para que el usuario pueda copiar su
proxy»; «en vez de ese vas a usar este 🛡 = 5994763481713217957».

### Añadido
- **Proxy copiable con un toque (parse_mode HTML):** cada línea generada
  viaja ahora en su PROPIO `<code>` (antes iban todas dentro de un único
  bloque `<pre>` conjunto). Un toque sobre una línea la copia completa,
  sin arrastrar a las demás — exactamente lo pedido para «copiar su
  proxy generado». El contenido sigue escapado: ningún proxy rompe el
  HTML del mensaje.

### Corregido
- **BUG-STATS-1 — el panel ya cuadra con la realidad:** los intentos de
  compra cancelados o fallidos dejan de contarse como pedidos, tanto en
  la tarjeta «💰 Dinero» del dashboard como en la ficha y la lista de
  clientes. Cada checkout abandonado (arrepentimiento, factura expirada,
  solicitud rechazada por la pasarela) dejaba un registro «cancelled» y
  el panel llegaba a «Pedidos: 1 completado · 1 esperando pago ·
  5 cancelados» cuando la tienda solo había vendido 1 pedido real de
  $1.00 — y la ficha del cliente mostraba «Pedidos: 3 (1 completados)».
  Ahora esa misma tienda muestra «Pedidos: 1 completado · 1 esperando
  pago» y la ficha «Pedidos: 1 (1 completado)», en línea con
  «Total gastado: $1.00». La contabilidad completa NO se toca: sigue
  íntegra en la base de datos y la auditoría; solo cambia lo que el
  panel MUESTRA.
- **Plural concordado en la ficha del cliente:** «1 completado» /
  «2 completados» (antes «1 completados»).

### Cambiado
- **🛡 reemplaza a 📦 en TODA la interfaz** (petición del propietario):
  «Mis proxies» (texto y botón), entregas, pedidos, ficha de producto,
  cotización, factura, aviso de actualización y alertas al admin. 📦 no
  tenía ID premium (se veía el emoji normal en medio de la interfaz
  premium); 🛡 viaja como emoji premium en los textos (ID nuevo
  5994763481713217957, que sustituye al anterior del catálogo) y como
  ICONO premium en los botones (Bot API 9.4), con la etiqueta limpia.
- **Lista de clientes con actividad real:** cada cliente muestra cuántos
  pedidos reales tiene («· 2 pedidos»); los que solo abrieron el bot se
  ven limpios, sin ruido.

## [1.8.2] — 2026-12-02

**Emojis premium en TODOS los botones (Bot API 9.4) + 3.ª tanda de IDs +
fuera el «Mobile Proxies» duplicado**, tras el reporte del propietario
(«haz que hasta los botones tengan sus emojis premium»; «¿por qué salen
2 Mobile proxies?»).

### Añadido
- **ICONOS premium en los botones (Bot API 9.4, feb 2026):** la API añadió
  `icon_custom_emoji_id` a `InlineKeyboardButton` y `KeyboardButton` («custom
  emoji shown before the text of the button», para bots con propietario
  Premium). Ahora TODOS los botones del bot — menú, tienda, panel admin,
  factura, entrega — llevan su icono premium: `btn()` convierte el emoji
  inicial de la etiqueta en icono (`app/bot/icons.py`) y la etiqueta queda
  limpia (sin emoji doble). Los botones sin emoji del catálogo («‹ Panel»,
  «✕ Cancelar», banderas de país, «✓ Cotizar») pasan intactos.
- **Degradación automática y total:** si la versión de aiogram es anterior a
  3.25 (campo inexistente) los iconos nacen desactivados; si la API rechaza
  el icono (propietario sin Premium), el primer rechazo los apaga para el
  resto del proceso y el markup ya construido se degrada devolviendo cada
  emoji a su etiqueta — `safe_edit()`/`enviar()` reintentan una vez y el bot
  jamás queda con una pantalla rota. El manejador global de errores también
  apaga los iconos ante ese rechazo.
- **`enviar()` en app/bot/utils.py:** los envíos de pantalla nueva
  (/start, /help, /cancel, /admin, /updateBot, factura, avisos FSM) pasan a
  un helper con `pe()` + degradación de iconos (antes `/admin` enviaba su
  dashboard SIN convertir a premium).
- **3.ª tanda de IDs premium del propietario:** 🕔 ℹ️ ⌛ ⌨ ⏸ 🌎 💵 🛟 🧱 🧾
  (y reconfirmados ⏪ ✅ 📄 🗃 🔎), siempre en sus dos variantes (con y sin
  U+FE0F).
- **Alias de gemelos visuales:** 🔍→🔎, 🌍→🌎, 🗓️→📅, 🔐→🔒 y 📋→📄 ahora
  usan el ID premium del par casi idéntico (degradan al glyph original sin
  premium).

### Corregido
- **BUG-SYNC-4 — «2 Mobile Proxies» en Productos y precios:** si el proveedor
  lista dos productos con el MISMO nombre (o el histórico local quedó doble
  tras un cambio de id), `sync_catalog` ahora fusiona los duplicados: se
  conserva la mejor fila (activa, disponible, con precio directo o costo
  verificado) y las demás se retiran con `meta.duplicado_de` (fila conservada:
  pedidos históricos y claves foráneas intactos). La agrupación es
  nombre+unidad+forma — el mismo nombre en unidad distinta son productos
  distintos y no se tocan. El resumen de «🔄 Sincronizar» informa
  «duplicados fusionados: N (nombres)»; el arreglo limpiará el duplicado ya
  existente en el primer «Sincronizar» tras actualizar.
- **ID de 📅 corregido:** el de la 2.ª tanda era erróneo; el propietario
  confirmó `5967412305338568701`.
- **`pe()` es IDEMPOTENTE (v1.8.1 latent bug):** llamadas dobles
  (p. ej. `safe_edit(call.message, pe("…"))` en las pantallas de /updateBot)
  podían anidar etiquetas `<tg-emoji>` y romper el parseo HTML de Telegram.
  Ahora los tramos ya convertidos se conservan intactos; además se eliminó
  el doble `pe()` de esos puntos.

### Cambiado
- **requirements.txt:** `aiogram>=3.25,<4` — primera versión con el campo
  `icon_custom_emoji_id` (Bot API 9.4). El Dockerfile y `/updateBot`
  instalan dependencias de requirements.txt, así que la actualización trae
  la versión correcta.

## [1.8.1] — 2026-12-02

**«Sincronizar» ya no borra los precios + 2.ª tanda de emojis premium**,
tras el reporte del propietario: al pulsar «🔄 Sincronizar» la lista de
productos quedaba entera «sin precio».

### Corregido
- **BUG-SYNC-1 — Sincronizar borraba los precios verificados:** el listado
  `GET /products` de la API NO publica coste (tri-state, `None` = «pendiente»),
  y `sync_catalog` machacaba `cost_cents`/`list_cents`/`cost_verified_at` con
  ese `None`: todos los productos quedaban «sin precio» y no vendibles hasta
  la siguiente verificación. Ahora el coste solo se toca si el listado lo
  trajo de verdad; si no, se conserva el verificado contra el price door.
- **BUG-SYNC-2 — El conciliador nunca re-verificaba costos:**
  `_maybe_verify_costs` llamaba `verify_costs()` SIN el argumento `provider`
  (TypeError). Cada re-verificación de 12 h abortaba el ciclo completo (con
  rollback de la conciliación de pagos de ese ciclo). Ahora pasa el cliente
  del proveedor.
- **BUG-SYNC-3 — «Sincronizar» no recuperaba los precios:** el botón solo
  sincronizaba; ahora también RE-VERIFICA los costos contra el price door al
  instante y muestra el resumen real («✅ Sincronizado ahora — catálogo: N
  nuevos, M actualizados · costos verificados: K»). Ack inmediato («⏳
  Sincronizando…») porque la verificación puede tardar; si el price door
  falla, el catálogo queda sincronizado, los precios guardados intactos y el
  motivo en pantalla.

### Añadido
- **2.ª tanda de emojis premium (32 IDs del propietario):** ⚠️ ⚡ ⛔ ✅ ✏️ ➕ ➖
  ⏪ 🗺️ 🌐 👆 👥 💱 💰 📊 🔎 🔢 📅 🚦 🚨 🚩 🚫 🛒 ⛵ 🛠 🤖 🏠 💲 (y 📄/🗃/🔒 ya
  existían). El catálogo pasa de 68 a 96 IDs. Duplicados de la lista
  (✅ ×2, 💰 con ID nuevo): última aparición gana, como `json.load`.
- **Variantes FE0F en ambas direcciones:** cada clave registra también su
  forma con/sin selector de variación («⚡» y «⚡️» convierten al MISMO
  emoji premium; antes solo se cubría una dirección y quedaba el emoji
  normal colado tras la etiqueta).
- **Tests de regresión v1.8.1** (`test_v181_regressions.py`): re-sincronizar
  conserva el coste verificado; el conciliador pasa el proveedor; el botón
  «Sincronizar» deja los precios visibles y muestra el resumen; los IDs
  nuevos existen con sus dos variantes FE0F.

### Nota sobre los botones
Telegram NO admite emojis premium en etiquetas de botones (el API envía el
texto de los botones sin entidades): los botones siguen usando el emoji
Unicode estándar y TODOS los textos de pantalla van con `tg-emoji`. Intentar
meter `<tg-emoji>` en un botón mostraría el HTML literal.

## [1.8.0] — 2026-12-02

**Dashboard claro, catálogo fácil y fuera credenciales**, tras el feedback
de uso del propietario sobre la v1.7.0.

### Mejorado
- **Dashboard en lenguaje llano (BUG-J):** el trío «Ingresos/Bruto/Neto»
  repetido tres veces (Hoy/7 días/30 días) confundía más de lo que
  informaba. Ahora tres tarjetas claras: 💰 **Dinero** (ganancia de hoy y
  del mes + pedidos en palabras: «1 completado · 5 cancelados»), 🚦
  **Tienda** (vendiendo/pausada, versión, saldo del proveedor con ⚠️ si
  está bajo el mínimo, productos a la venta) y 📌 **Por atender** (SOLO lo
  pendiente; si no hay nada, «✅ Todo al día»). Fuera tecnicismos
  («aprovisionamiento real», «umbral», «modo proveedor: live (comercial)»).
- **Productos y precios fácil (BUG-K):** la lista ya no repite DOS botones
  por producto (Deshabilitar + Precio × 11 = 22 botones): ahora es UN
  botón por producto con su estado y su precio de venta
  («✅ Residential Lite · $1.00/GB») y al tocarlo abre la FICHA con estado,
  costo, precio, ganancia por unidad (con aviso «⚠️ Vas PERDIENDO…» si
  vende por debajo del costo) y solo dos acciones: «💰 Cambiar precio» y
  «⏸ Pausar / ▶ Activar venta».
- **Editor de precio simplificado:** steppers ±$1.00/±$0.50/±$0.10 (fuera
  el ±$0.05), presets del costo ×2/×3/×4 (etiqueta «×2 = $0.80»),
  «Automático» y UNA salida («‹ Volver al producto»).
- **Interruptor de ventas por su acción:** el botón muestra lo que HACE
  («▶ Activar ventas» / «⏸ Pausar ventas») y los avisos hablan de ventas
  («Ventas activadas»), no de «aprovisionamiento» ni de «gate».

### Eliminado (petición del propietario)
- **Botón «🔐 Credenciales» y su pantalla** (junto con «💰 Informe de
  costos», «💵 Verificar costes» y «👁 Ver retirados» del catálogo —
  utilidades puntuales que solo añadían ruido). Los diagnósticos que
  hacía «Credenciales» los muestra el pre-vuelo de «▶ Activar ventas»
  cuando algo falla; los costos los verifica la sincronización y el
  scheduler automáticamente; los retirados siguen gestionados por
  servicio. Las funciones de servicio (`verify_costs`, `costs_report`,
  `verify_gateway_auth`) siguen intactas para el arranque, el scheduler
  y el pre-vuelo.

### Corregido
- **BUG-L:** el botón «‹ Productos y precios» + «‹ Panel» del editor de
  precio dejaba DOS salidas para lo mismo; ahora una sola («‹ Volver al
  producto»), y pausar/activar la venta ya no te expulsa de la ficha del
  producto (antes volvía a la lista y perdías el contexto).

## [1.7.0] — 2026-12-02

**Panel admin 100% por botones + /updateBot + emojis premium**, tras
revisión integral de bugs y del sistema de diseño. El panel ya no pide
teclear NADA (excepto el payment_id de NOWPayments, dato que solo existe en
el panel externo de la pasarela).

### Corregido (bugs reales encontrados en la revisión)
- **BUG-A (v1.6.4):** la confirmación de precio mostraba el literal
  `#{pid}` — el mensaje se construía con una cadena NO f-string. Sustituido
  por el editor por botones (ya no existe esa pantalla).
- **BUG-B:** handler `noop` registrado DOS veces (purchase.py y
  admin_ops.py); el segundo era código muerto. Eliminado el duplicado.
- **BUG-C:** `safe_edit` reenviaba la pantalla como mensaje nuevo en
  CUALQUIER `TelegramBadRequest`, incluido «message is not modified»: un
  doble clic sobre el mismo botón duplicaba la pantalla. Ahora ese caso se
  ignora en silencio; solo los errores reales de edición reenvían.
- **BUG-D:** Habilitar/Deshabilitar producto te devolvía SIEMPRE a la
  página 0 del catálogo (la acción perdía la página). Ahora el callback
  lleva `pid.pagina` y conservas donde estabas.
- **BUG-E:** «Reintentar aprovisionamiento» no re-renderizaba nada: la
  pantalla quedaba congelada con el pedido ya procesado. Ahora se
  actualiza la vista de Alertas.
- **BUG-F:** el panel seguía pidiendo TECLEAR valores (recargo global,
  comisión, beneficio mínimo, suelo, precio por producto, motivo de
  suspensión, respuesta de ticket, resolución de abuso) — contradecía el
  rediseño «todo por botones». Todo reemplazado por editores de botones.
- **BUG-G:** al verificar un pago de un pedido YA COMPLETADO, la pantalla
  no ofrecía acceso a la entrega: había volver al menú y entrar a «Mis
  proxies». Ahora la pantalla de estado lleva «🔑 Generar líneas» directo.
- **BUG-H:** «Mis pedidos» solo mostraba los últimos 10, sin forma de ver
  el resto. Ahora está paginado («⬇️ Ver más»).
- **BUG-I:** el guard anti-tecleo solo cubría texto: una foto/sticker/nota
  de voz durante la selección de cantidad se descartaba en silencio. Ahora
  cualquier contenido recibe la guía con el teclado de cantidad. Además,
  los comandos (/admin…) ya no quedan atrapados en el guard.

### Añadido
- **/updateBot (solo admins):** actualización del bot DESDE el propio bot.
  Busca en GitHub (VERSION + último commit), muestra la novedad, instala
  (descarga el tarball oficial, sustituye código, instala dependencias,
  aplica migraciones) y reinicia el proceso con `os.execv` — funciona en
  Docker y en VPS bare metal, sin git ni socket de Docker. También en el
  dashboard: «♻️ Actualizar bot». Confirmación antes de instalar/reiniciar;
  NUNCA toca .env, base de datos ni credenciales. Config: `UPDATE_REPO`,
  `UPDATE_BRANCH`, `GITHUB_TOKEN` (opcional).
- **Emojis premium en toda la interfaz:** catálogo de 60+ emojis premium
  con sus IDs reales (`app/bot/emojis.py`), conversión automática a
  `<tg-emoji>` en TODAS las pantallas vía `safe_edit`/`pe()` con
  degradación elegante a emoji normal (si el bot aún no tiene nombres
  adicionales en Fragment). Soporta `emojis_premium.json` junto al proceso
  para ampliar el catálogo sin tocar código (mismo formato del detector).
- **Editor por botones del precio de venta por producto:** steppers
  (±$1.00/±$0.50/±$0.10/±$0.05), presets del costo (×2/×3/×4) y
  «♻️ Automático» — cada toque guarda y re-renderiza.
- **Editores por botones del precio automático** (recargo global, comisión
  estimada, beneficio mínimo, suelo de precio): steppers + presets con
  límites y aviso de «límite alcanzado»; cada toque queda en audit_logs.
- **Motivos de suspensión predefinidos** (spam, abuso, fraude, reventa,
  condiciones) por botones; el cliente recibe el motivo completo.
- **Respuestas rápidas de tickets** por botones (5 plantillas; «resuelto»
  cierra el ticket) y **resoluciones predefinidas de abuso**.
- El dashboard muestra la **versión instalada**.

### Cambiado
- La entrada FSM del panel se reduce a la recuperación de `payment_id`
  NOWPayments (única pieza que requiere un dato externo, sin botón posible).
- El detalle del ticket se re-renderiza tras responder (antes volvías a la
  lista de alertas sin contexto).

## [1.6.11] — 2026-12-02

**Bot 100% por botones + entrega rotativa/país**, con el contrato de
generación de líneas verificado contra la documentación oficial
(hproxy.com/docs/proxy-api/plans, sección «Rotating vs sticky sessions» y
«POST /plans/{id}/generate»). Sin pantallas de tecleo para el cliente: toda
la interacción comercial ocurre con botones inline.

### Corregido (contrato oficial de generación)
- **Las líneas «rotativas» nunca rotaban**: el bot enviaba SIEMPRE
  `stickyMinutes=10` en `POST /plans/{id}/generate` (y exigía país).
  Según la documentación oficial, la línea es ROTATIVA solo cuando el cuerpo
  OMITE `stickyMinutes`, y la rotación es GLOBAL cuando OMITE `country`.
  Ahora (`client.py`, `orders.py`, `mock.py`): `country=None` y
  `sticky_minutes=None` omiten los campos — nunca se envían como `null`
  (el cuerpo es estricto: `400 invalid_body`).
- **Elección de entrega**: al generar líneas el cliente elige
  🔄 **Rotativa** (IP variable, sin país) o 🌍 **Por país** (rejilla de 16
  países con banderas), y luego 🔄 **IP cambiante** o 📌 **IP fija**
  (sticky), y al final la cantidad — todo por botones.

### Cambiado (todo por botones)
- **Cantidad de compra sin teclear**: paquetes predefinidos por unidad
  (GB: 1/5/10/25/50/100 · IPs: 1/2/5/10/25, acotados al mínimo/máximo del
  producto) más los pasos finos −/+ y Mínimo/Máximo que ya existían. Se
  ELIMINA la entrada manual (`waiting_quantity` ya no procesa `F.text`).
  Si el cliente teclea texto durante la selección, recibe una guía amable
  con el teclado de cantidad re-renderizado (la pantalla nunca se rompe).
- **Generación de líneas stateless**: todo el contexto (modo · país ·
  sesión · cantidad) viaja en `callback_data`; se elimina el estado FSM
  `DeliveryStates` (ya no hay sesiones que caduquen a mitad del flujo ni
  estados huérfanos tras un reinicio). La cantidad de líneas se elige con
  presets 1/2/3/5/10/20 (antes «Escribe cuántas líneas quieres (1–20)»).
- **Pantallas de entrega rediseñadas**: tipo de líneas con explicación de
  uso, comportamiento de la IP, y entrega final con la configuración
  elegida (país/modo + tipo de sesión) en tarjeta visual del sistema.

### Notas
- La generación sigue siendo gratis y repetible (el tráfico solo se consume
  al usar las líneas): la pantalla lo comunica explícitamente.
- El panel de administración conserva entradas puntuales por texto para
  valores libres (precios exactos, motivos, respuestas de tickets): es
  herramienta interna del operador, no parte del flujo del cliente.
- La integración NOWPayments (v1.6.9) y los contratos comerciales
  (v1.6.10) no se modifican.

## [1.6.10] — 2026-12-01

**Corrección integral del ciclo comercial HProxy** (contabilidad,
aprovisionamiento e idempotencia), auditada contra la documentación y la
spec OpenAPI OFICIALES del proveedor (hproxy.com/docs, /docs/proxy-api/reseller,
/docs/proxy-api/products, /docs/proxy-api/orders, /docs/proxy-api/plans,
/docs/proxy-api/webhooks, llms-full.txt y openapi.json). Resuelve el incidente
real del pedido HJ-20261201-4A99 (residential-lite 1 GB, venta 100 c, pago
NOWPayments 6204855078 finished) y todas las incompatibilidades confirmadas
con la API. La integración NOWPayments (v1.6.9) NO se toca.

### Causas raíz confirmadas del incidente
1. **BUG-01 (409 price_changed)**: el aprovisionamiento enviaba
   `expected_amount_cents = order.total_cents` — el PRECIO DE VENTA del bot
   (100 c) — cuando el contrato oficial exige el `amountCents` de la
   cotización del proveedor (el precio de PANEL a nuestros precios: 50 c).
   HProxy respondía «The total is now $0.50» y rechazaba la orden sin cobrar.
2. **BUG-02 (409 already_applied)**: el cliente HTTP leía el código máquina
   del campo `error` del cuerpo de error. La envolvente oficial es
   `{"error": <prosa humana>, "code": <código máquina>, "requestId": ...}`:
   la prosa («This credit movement was already applied.») nunca coincidía con
   `already_applied`, así que el reintento idempotente del crédito se
   trataba como fallo y el pedido se quedaba en revisión.

### Corregido
- **Envolvente oficial de errores** (`app/integrations/hproxy/client.py`): el
  código máquina se lee SIEMPRE de `body["code"]`; la prosa de `error` jamás
  se convierte en código (solo tokens snake_case exactos legados). 429 con
  `Retry-After` → `RateLimitedError`; 401/403 → `ProviderAuthError`.
- **Excepciones tipadas** (`schemas.py`): `ProviderPriceChanged` (con
  `new_amount_cents`/`new_unit_price_cents`/`new_quantity` del cuerpo
  oficial), `CreditAlreadyApplied`, `CustomerCreditInsufficient`,
  `RevokeExceedsCredit`, `ProviderAuthError`, `RateLimitedError`.
- **expected_amount_cents correcto** (`orders.py`): se cotiza CON la cabecera
  `X-Reseller-Customer-Id` y se envía el `amountCents` autoritativo — nunca
  el precio de venta ni el coste. El precio histórico del pedido
  (total_cents/cost_quote_cents) NUNCA se modifica.
- **Crédito del cliente = SOLO el faltante** (BUG-04): se lee GET /customer
  (creditCents) y se abona `max(0, amountCents − crédito actual)` con
  request_id estable `grant-{number}`. La diferencia venta−comercial jamás
  genera crédito reutilizable no previsto. El residual histórico queda
  documentado (auditoría `provider.credit_skipped_residual`) y NO se revoca
  automáticamente.
- **409 already_applied** tratado como movimiento previamente aplicado de la
  MISMA intención (request_id propio determinista), en el cliente Y en el
  servicio; ningún otro 409 se interpreta como éxito (duplicate → clave
  versionada persistida y auditada, una sola vez).
- **409 price_changed** (BUG-03): re-cotización autoritativa + revalidación
  de política comercial + reintento LIMITADO (máx. 2 correcciones) SOLO si el
  nuevo importe es compatible con lo pagado (importe ≤ pagado y margen según
  política). Si sube el importe ya abonado, se completa el faltante con un
  movimiento NUEVO y versionado (`grant-{number}-pN`). Sin extraer importes
  de textos de error; sin eliminar `expected_amount_cents`.
- **Contabilidad** (BUG-04): el asiento de coste usa el `yourCostCents`
  verificado al aprovisionar (`provider_cost_cents`), no el `amountCents`
  comercial (que debita el CRÉDITO del cliente). Nuevas columnas
  `orders.provider_amount_cents` y `orders.provider_cost_cents`
  (migración 0004, NULLable y NO destructiva; importes históricos intactos).
- **Idempotencia integral** (BUG-05): `provider_transactions` deduplicado por
  (provider, kind, external_ref); reintento único inmediato con la MISMA
  Idempotency-Key ante resultado incierto (timeout/5xx — convergencia
  oficial); persistencia de clave, importes y estado en cada etapa;
  recuperaciones simultáneas resueltas por transición atómica (un ganador).
- **Reversión oficial** (BUG-02/BUG-04): los reembolsos revocan el crédito
  REALMENTE abonado (sumatorio de `credit_grant`) con `direction=revoke` y
  request_id estable `revoke-{number}`; `revoke_exceeds_credit` se propaga
  tipado con la cifra restante que nombra el proveedor.
- **Diagnósticos administrativos** (BUG-07): `customer_credit_insufficient`
  y `reseller_balance_insufficient` con lectura GET /customer, faltante
  exacto y aviso explícito de que NO se pide otro pago al cliente.
- **Mock fiel a la API oficial** (`mock.py`): envolvente {error, code,
  requestId}, amountCents ≠ yourCostCents ≠ listCents ≠ marginCents (panel
  50/GB, coste 40/GB, lista 55/GB), crédito del cliente exigido por la orden,
  409 reales (already_applied / price_changed con cuerpo oficial / duplicate /
  revoke_exceeds_credit), door de precios por instancia.
- **Panel admin** (BUG-08): la vista de incidencia muestra importe comercial,
  coste, orden remota y su estado, para recuperar pedidos en revisión con
  información completa.

### Añadido
- **Cliente**: `GET /customer` (perfil + creditCents del cliente final) y
  `GET /orders?limit&offset` (historial paginado oficial, diagnóstico de
  recuperación). Parseo oficial `billingType`, `marginCents`.
- **Pruebas**: `tests/integration/test_v1610_regressions.py` — 20 casos de
  regresión comercial (los 20 exigidos, incluida la regresión EXACTA del
  incidente) + 9 pruebas unitarias nuevas del cliente contra cuerpos
  oficiales. Suite completa: 339 passed, 1 skipped.

### Conservado sin cambios
- NOWPayments v1.6.9 (facturas alojadas, moneda libre, API Key + IPN Secret,
  callback por factura, HTTP con IP pública, conciliación, recuperación por
  payment_id). Sin JWT, sin correo/contraseña, sin moneda fija, sin dominios
  obligatorios, sin nuevas configuraciones de red.
- Catálogo, productos y experiencia de usuario.
- `admin_retry_provisioning` (reintento con la MISMA Idempotency-Key) y la
  recuperación manual de pagos antiguos (adjuntar payment_id verificado).

## [1.6.9] — 2026-12-01

**Notificaciones NOWPayments automáticas con el mecanismo exacto de BotUlp**:
detección automática de la IP pública del VPS y callback IPN individual por
factura, sin depender del webhook global de la cuenta ni de un dominio
configurado. Adaptado a Docker Compose + FastAPI. El flujo de facturas v1.6.5
queda intacto (enlace alojado + libre elección de criptomoneda) y las
credenciales obligatorias siguen siendo SOLO **API Key + IPN Secret**.

### Añadido (modelo BotUlp, adaptado)
- **Detección automática de IP pública** (`app/config.py`): si `PUBLIC_BASE_URL`
  está vacía, al arrancar se consulta ipify → ifconfig.me → ipinfo.io →
  checkip.amazonaws.com → icanhazip (con socket UDP hacia 8.8.8.8 como
  reserva); el resultado se cachea y fija en `AUTO_PUBLIC_IP`. Equivalente a
  config.py:98-199 de BotUlp.
- **Callback IPN individual por factura** (`app/services/payments.py`): la
  factura alojada (POST /v1/invoice) nace SIEMPRE con su `ipn_callback_url`
  cuando hay URL resuelta — dominio (`PUBLIC_BASE_URL`, vía Nginx existente) o
  `http://IP_PUBLICA:API_PORT/webhook/nowpayments[/token]` detectado
  automáticamente. Equivalente a nowpayments.py:345-365 de BotUlp: sin
  dependencia del webhook global del panel.
- **Reintento sin callback si NOWPayments rechaza la URL IPN** (400/422
  mencionando ipn/callback): la factura NO se pierde; se reintenta sin callback
  y el pago queda detectable por conciliación o recuperación manual
  (auditoría `payment.ipn_callback_rejected`), patrón idéntico al de BotUlp.
- **Arranque con resolución y log del callback** (`app/main.py`):
  `resolve_ipn_callback_at_startup()` detecta la IP FUERA del event loop y
  anuncia la URL final ANTES de la primera factura; el servidor IPN (FastAPI)
  y el conciliador siguen arrancando automáticamente, como en bot.py:303-316
  de BotUlp.
- **Docker Compose configurable** (`docker-compose.yml`, `.env.example`):
  nuevo `API_PUBLISH_BIND` (defecto `127.0.0.1`, seguro). Con
  `API_PUBLISH_BIND=0.0.0.0` el puerto de la API queda publicado a Internet
  para el callback directo http://IP:PUERTO. La ruta IPN conserva sus tres
  barreras: token en la ruta, firma HMAC-SHA512 y deduplicación; `/health` es
  de solo lectura.
- **Validación de configuración ampliada** (`validate_runtime`): aviso cuando
  el callback directo no puede llegar (puerto publicado solo en 127.0.0.1),
  aviso si falta IPN Secret, y recomendación del token de ruta también con
  callback auto-detectado.
- **IP fijable a mano**: `AUTO_PUBLIC_IP` para VPS con NAT 1:1 donde la
  detección devolvería la IP equivocada.

### Verificado contra la documentación oficial (restricciones REALES del callback)
- **HTTPS NO es requisito del callback IPN** (HelpCenter «IPN and how to
  setup» + colección oficial de Postman: `ipn_callback_url` «should contain
  "http" or "https"»). Lo que la documentación SÍ exige:
  1. URL **pública** («we cannot send callbacks to your localhost»),
  2. endpoint **sin autorización** en el camino,
  3. respuesta en **≤3000 ms**,
  4. firewall sin bloqueo — si aplica, permitir las IPs de NOWPayments:
     `51.89.194.21` · `51.75.77.69` · `138.201.172.58` · `65.21.158.36`.
  El aviso de v1.6.8 que presentaba HTTPS como requisito de NOWPayments pasa
  a RECOMENDACIÓN (cifra el cuerpo; la autenticidad ya la garantiza la firma
  HMAC). El webhook de TELEGRAM sí exige HTTPS real (Bot API) y sigue
  validado solo contra `PUBLIC_BASE_URL`.
- La implementación HTTP con IP pública es ADMITIDA: el servidor FastAPI ya
  escucha en 0.0.0.0 dentro del contenedor; la única restricción real en esta
  tienda es el binding del puerto publicado por Docker (127.0.0.1 por
  defecto, v1.6.8) — con `API_PUBLISH_BIND=0.0.0.0` el callback directo
  funciona sin Nginx ni dominio.

### Conservado sin cambios (requisito del titular)
- Factura alojada v1.6.5 EXACTA: NUNCA se envía `pay_currency`; el cliente
  elige LIBREMENTE cualquier criptomoneda en la página de NOWPayments.
- Credenciales obligatorias: SOLO `NOWPAYMENTS_API_KEY` + `NOWPAYMENTS_IPN_SECRET`
  (sin email/contraseña/JWT).
- Validación de firma IPN (HMAC-SHA512 oficial), asociación invoice_id ↔
  pedido, deduplicación por hash, verificación con GET /v1/payment/{id} y
  prevención de operaciones duplicadas (transición atómica is_final).
- Recuperación manual de pagos antiguos («Adjuntar payment_id NOWPayments»).
- Conciliador (600 s), minería de `webhook_events` y estados parciales
  (partially_paid → revisión humana).
- Configuración Nginx existente (`deploy/nginx.conf`): se reutiliza tal cual
  cuando hay dominio; documentada la vía directa sin Nginx.

### Corregido
- **Versionado**: el commit v1.6.8 anunciaba «v1.6.7» al arrancar —
  `app/__init__.py` no se había actualizado junto con `VERSION` y
  `pyproject.toml`. Ahora las tres fuentes están sincronizadas y un test
  (`tests/unit/test_version_consistency.py`) impide que la deriva vuelva a
  ocurrir (incluye la entrada de CHANGELOG en la comprobación).

## [1.6.8] — 2026-12-01

**Flujo original v1.6.5 restaurado EXACTO + modelo BotUlp definitivo** (requisito
del titular): el cliente recibe el enlace de NOWPayments y elige LIBREMENTE
cualquier criptomoneda en su página; NO se fija ninguna moneda, NO se modifican
la generación de enlaces ni la creación de facturas y NO existen credenciales
nuevas obligatorias. La tienda funciona SOLO con **API Key + IPN Secret**.

### Por qué se revierte el pago pre-creado de v1.6.7
`POST /v1/invoice-payment` («Create payment by invoice») exige fijar
`pay_currency` — es INCOMPATIBLE con la libre elección de criptomoneda en la
página alojada. Mantenerlo hubiera fijado la moneda de todos los pagos. Se
elimina del cliente junto con el JWT:

- `POST /v1/auth` y el Bearer JWT (v1.6.6 BUG-01) eliminados del cliente: el
  listado `GET /v1/payment/?invoiceId=` exige credenciales del panel
  (email + contraseña) que esta tienda NUNCA almacenará. Sin ese código ni
  esas variables de configuración (`NOWPAYMENTS_PAY_CURRENCY`,
  `NOWPAYMENTS_AUTH_EMAIL`, `NOWPAYMENTS_AUTH_PASSWORD` dejan de existir).
- `create_invoice` NUNCA envía `pay_currency` (campo OPCIONAL oficial: «If not
  specified, can be chosen on the invoice_url»): flujo v1.6.5 intacto, misma
  pantalla «💳 Pagar ahora».
- Autenticación del cliente: SOLO `x-api-key` en todos los endpoints usados
  (POST /invoice, GET /payment/{id}, GET /merchant/coins, GET /min-amount).

### Detección, verificación y conciliación (lo único que cambia)
- **Detección**: el `payment_id` llega por el **IPN firmado** (HMAC-SHA512 con
  el IPN Secret) — callback por factura (`ipn_callback_url` con
  `PUBLIC_BASE_URL`) o configurado a nivel de panel. Es la ÚNICA vía automática
  cuando la moneda se elige en la página (limitación OFICIAL documentada: el
  listado por factura exige JWT del panel). Sin `PUBLIC_BASE_URL` la factura se
  registra sin callback con auditoría `payment.invoice_without_ipn` y el
  arranque avisa con el diagnóstico exacto.
- **Verificación**: `GET /v1/payment/{payment_id}` con x-api-key, intacta. La
  moneda que reporta la API verificada se registra en el pago (auditoría).
- **Descubrimiento**: minería de `webhook_events` (IPN firmados ya recibidos,
  sin red ni credenciales del panel) como única vía; sin eventos el resultado
  es `no_discovery` — «todavía no consta actividad de pago» honesto, NO error
  de pasarela (BUG-03 preservado).
- **Conciliación**: idéntica a v1.6.6 (parcial→finished, aislamiento por pago,
  minería + recuperación manual con payment_id del panel y
  `recover_order_payment`).

### Conservado de versiones posteriores (correcciones válidas)
- v1.6.6: máquina de estados MONÓTONA, IPN idempotente (dedup por hash),
  mensajes honestos del botón, asociación estricta invoice/order (no se
  contabilizan pagos ajenos), conciliador con aislamiento por pago.
- v1.6.7: minería de webhook_events, adopción de hermano decisivo
  (`payment.readopted_sibling`), recuperación manual verificada del admin y
  rechazo de payment_id ajenos (`payment.recover_rejected`).

### Pruebas
- 279 passed, 1 skipped. Sustituciones: `test_np_jwt_client` →
  `test_np_client_v168` (cliente sin código JWT, factura sin `pay_currency`,
  401 sin reintentos, secretos fuera de logs); `test_v167_regressions` →
  `test_v168_regressions` (flujo completo sin credenciales del panel, minería,
  adopción de hermano, conciliador, recuperación, garantía HTTP sin
  Authorization y sin moneda); adaptados v1.6.0/v1.6.6/v1.2.0 (descubrimiento
  por IPN/minería en lugar del listado por JWT).

## [1.6.7] — 2026-12-01

NOWPayments **sin email ni contraseña del panel**: toda la integración funciona
con API Key + IPN Secret (mismo modelo que BotUlp). El pago se crea DESDE la
factura con el endpoint oficial `POST /v1/invoice-payment` y el `payment_id`
queda guardado desde la creación; el JWT de `GET /v1/payment/` (que exigía
`NOWPAYMENTS_AUTH_EMAIL`/`NOWPAYMENTS_AUTH_PASSWORD`) queda como respaldo
OPCIONAL. La experiencia de compra en Telegram se conserva intacta (misma
factura alojada y botón «💳 Pagar ahora»).

### Arquitectura de pagos (POST /v1/invoice-payment)
- Nuevo `NowPaymentsClient.create_payment_from_invoice` (endpoint OFICIAL de la
  colección Postman, **solo x-api-key**): crea el pago de la factura con la
  moneda fijada y devuelve `payment_id` + estado desde la creación.
- `NOWPAYMENTS_PAY_CURRENCY` (nueva variable OPCIONAL, recomendada): moneda de
  pago fija. Con ella, «Ya pagué», la verificación del IPN y el conciliador
  funcionan SOLO con `GET /v1/payment/{payment_id}` (x-api-key) — sin JWT.
- Si `invoice-payment` falla (p. ej. moneda bajo el mínimo) la compra NO se
  bloquea: degradación controlada al modo v1.6.0 (moneda elegida en la página,
  pago por IPN). Si la factura con moneda fija se rechaza por 4xx, se reintenta
  sin moneda (misma garantía). Auditoría: `payment.invoice_payment_failed`,
  `payment.invoice_currency_fallback`, `payment.invoice_created.payment_id_known`.
- `NOWPAYMENTS_AUTH_EMAIL`/`NOWPAYMENTS_AUTH_PASSWORD` pasan a OPCIONALES: solo
  alimentan el respaldo de descubrimiento por listado. Sin ellas el arranque ya
  no avisa de 401; en su lugar recomienda `NOWPAYMENTS_PAY_CURRENCY`.

### Descubrimiento sin JWT y recuperación de facturas históricas
- Nueva minería de `webhook_events` (firma HMAC válida): los IPN ya entregados
  traen `payment_id` + estado; el descubrimiento los usa como PRIMERA vía (sin
  red ni JWT) con la misma precedencia de estados de v1.6.6 y validación
  invoice_id/order_id (no se contabilizan pagos ajenos).
- Sin credenciales JWT el listado NO se intenta (antes: 401 «Authorization
  header is empty» en cada intento/ciclo): el conciliador lo contabiliza como
  `no_discovery` (no es un error) y el botón «Ya pagué» mantiene el mensaje
  honesto de verificación fallida (BUG-03 intacto).
- «Ya pagué» (v1.6.7): si el pago conocido sigue `waiting` y existe OTRO pago
  de la misma factura con estado superior (IPN firmado o listado opcional), se
  ADOPTA el hermano decisivo y se verifica (auditoría
  `payment.readopted_sibling`); nunca rebobina.
- Nueva operación de panel «🧾 Adjuntar/Recuperar payment_id NOWPayments»
  (Alertas → pedido pendiente/en revisión): el admin aporta el payment_id
  auténtico desde el panel de NOWPayments; el bot lo VERIFICA contra
  `GET /v1/payment/{id}`, exige asociación (invoice_id u order_id) y aplica el
  estado con la máquina v1.6.6 (un `finished` tras parcial aceptado concilia).
  Rechazos auditados (`payment.recover_rejected`): nada se fuerza a mano.
- El pedido real pendiente del incidente NO exige nuevo pago ni factura nueva:
  si su `payment_id` ya está en la base (IPN) se concilia por consulta; si no,
  se recupera con su payment_id auténtico desde el panel.

### Conservado de v1.6.6
- Máquina de estados MONÓTONA (`partially_paid` → revisión; `finished` tras
  parcial aceptado → concilia), IPN idempotente, aislamiento por pago en el
  conciliador, mensajes honestos del botón «Ya pagué», cliente JWT con caché/
  renovación/1 reintento (ahora opcional) y las 267 pruebas previas.

### Pruebas
- 16 regresiones nuevas (`tests/integration/test_v167_regressions.py`): pago
  desde la factura con payment_id guardado; compra completa sin email/
  contraseña y sin llamar al listado; fallo de invoice-payment sin bloquear;
  fallback por moneda rechazada; IPN con pago pre-creado; minería de eventos +
  adopción de hermano finished; conciliador sin JWT (con y sin pagos);
  recuperación admin auténtica y rechazo de pago ajeno; panel (revisión y
  pendiente antiguo); cliente HTTP garantiza x-api-key sin Authorization;
  normalización de la moneda. **Total: 283 passed, 1 skipped** (todo simulado,
  sin cargos reales). La guarda de endpoints (v1.4.0) incorpora
  `POST /invoice-payment` como endpoint oficial permitido.

## [1.6.6] — 2026-12-01

Corrección crítica de NOWPayments y conciliación de pagos reales. Causa raíz
del incidente de producción (primera compra real, pedido pendiente):
**GET /v1/payment/?invoiceId=… exige Bearer JWT y el cliente solo enviaba
x-api-key** — la API real respondía 401 «Authorization header is empty (Bearer
JWTtoken is required)», el descubrimiento de pagos nunca funcionó y el 401 se
presentaba al cliente como «Todavía no consta actividad de pago».

### BUG-01 — Autenticación JWT (causa raíz confirmada)
- Cliente: `POST /v1/auth` con `NOWPAYMENTS_AUTH_EMAIL`/`NOWPAYMENTS_AUTH_PASSWORD`
  (credenciales del PANEL), token cacheado en memoria, reutilizado mientras sea
  válido, renovado por expiración (claim `exp`; margen 30 s y fallback 4 min,
  mismo criterio del SDK oficial: el token documentado caduca en ~5 min) y
  renovación + UN reintento ante un 401. Autenticaciones simultáneas
  serializadas con `asyncio.Lock` (una sola en vuelo). Diagnóstico claro en el
  arranque (`validate_runtime`) y en logs SIN exponer secretos.
- `GET /v1/payment/` pasa por `_request_bearer` (x-api-key + Bearer);
  `GET /v1/payment/{id}` sigue siendo solo x-api-key (SDK oficial).
- Nuevo error tipado `NpAuthError` (subclass de `NpError`): el rechazo de
  autenticación es distinguible de la ausencia real de pagos.

### BUG-02 — Descubrimiento y asociación de pagos
- El descubrimiento por invoiceId VALIDA cada candidato: descarta transacciones
  de otra factura o de otro pedido (`order_id`), no adopta «el primero» a
  ciegas: precedencia por estado (finished > partially_paid > activos >
  terminales) y a igualdad el más reciente; TODOS los candidatos quedan
  auditados en `raw_payload.discovered_payments` (y los excluidos en
  `excluded_payments`). La factura puede tener varios pagos (reintentos del
  cliente en la página alojada).

### BUG-03 — Botón «Ya pagué» honesto
- Distingue consulta exitosa sin pagos («Todavía no consta actividad de pago»,
  legítimo) de fallo de comunicación (401 sin JWT, 429, red, timeout, 5xx):
  ahora muestra «⚠️ No pudimos verificar tu pago en este momento. Si ya
  realizaste la transferencia, no vuelvas a pagar. Intenta verificar nuevamente
  más tarde». Un error de la pasarela JAMÁS se presenta como «no hay actividad».

### BUG-04 — Máquina de estados y reconciliación parcial→finished
- Maquinaria de estados MONÓTONA (rank oficial): eventos reordenados o
  duplicados no rebobinan un estado más avanzado.
- Diferencia parcial PENDIENTE (`partially_paid` → revisión humana, política
  existente) de parcial ACEPTADO (`finished` — la factura se cierra cuando el
  comercio acepta el pago en el panel de NOWPayments → se concilia: auditoría
  `payment.partial_accepted`, alerta al admin con el faltante y pedido
  continúa `paid → provisioning`). Era la validación local que rechazaba
  permanentemente el pedido real: `reconcile_pending` excluía los pagos en
  `partially_paid` (ya finales) y `apply_status` re-clasificaba cualquier
  `finished` con faltante como parcial.

### BUG-05 — Webhooks IPN
- Deduplicación solo por `IntegrityError` del hash del cuerpo (otros errores de
  integridad se relanzan: nada se responde «duplicate» por un fallo interno).
- Guard de monotonicidad aplicado a los IPN: un callback tardío («waiting» tras
  «finished») es un no-op; el webhook «finished» sigue verificándose contra
  `GET /payment/{id}` antes de aceptar; el fallo de verificación queda
  registrado (`event.status=failed`) y es recuperable por el conciliador.

### BUG-06 — Conciliador
- AISLAMIENTO por pago: un fallo de la pasarela en UN pedido (401/429/red) no
  interrumpe la conciliación de los demás; el reporte incluye
  `error_kinds` por clase de fallo.
- Los pagos en `partially_paid` permanecen en la cola de conciliación hasta
  30 días (ventana `PARTIAL_RECHECK_DAYS`): la aceptación del parcial en el
  panel (partially_paid → finished) reconcilia el pedido automáticamente.
- El poll de aprovisionamiento aísla fallos por orden. El botón «Ya pagué»
  verifica bajo demanda (sin esperar los 600 s del ciclo, ya existente) y
  `RECONCILE_INTERVAL_MINUTES` sigue siendo configurable.

### Recuperación de pedidos anteriores a la actualización
- El pedido pendiente real (parcial aceptado, `finished` en NOWPayments) se
  reconcilia por consulta auténtica a la API: sin nueva factura, sin tocar la
  base de datos a mano, sin forzar estados, idempotente ante verificaciones
  simultáneas de Telegram, IPN y conciliador.

### Configuración nueva (`.env.example` / README / docs)
- `NOWPAYMENTS_AUTH_EMAIL`, `NOWPAYMENTS_AUTH_PASSWORD` (email y contraseña de
  la cuenta del panel de NOWPayments — para el JWT del listado de pagos).

### Pruebas
- 9 pruebas unitarias del cliente JWT (`tests/unit/test_np_jwt_client.py`):
  Bearer+reutilización, expiración y renovación, 401 con reintento único, 401
  persistente, ausencia de credenciales, 429/5xx, GET /payment/{id} sin JWT,
  concurrencia (1 sola autenticación para 5 llamadas) y ausencia de secretos
  en logs.
- 16 regresiones de integración (`tests/integration/test_v166_regressions.py`):
  los 16 casos obligatorios del incidente, incluida la recuperación del pedido
  anterior a la actualización y la conciliación del parcial aceptado.
- Ajustes de semántica oficial: el parcial pendiente de prueba usa
  `partially_paid` (estado real de NOWPayments) y «API caída» ya no se muestra
  como «sin actividad». Suite completa: **267 passed, 1 skipped**.

## [1.6.5] — 2026-12-01

Panel limpio y fácil de usar (lo pedido): fuera lo innecesario, una sola
sección de productos y precios.

**Fuera del panel (innecesario):**
- «📤 Exportar»: los CSV no caben en el menú diario (los informes viven en
  el bot y el script de costos).
- «🔧 Mantenimiento» como sección: lo esencial quedó directo en el
  dashboard — «🔁 Aprovisionamiento» (gate LIVE_ORDERS con pre-vuelo de
  solo lectura) y «🔐 Credenciales» (prueba en vivo de NOWPayments y
  HProxy). Balance manual y umbral de saldo salen del panel (los ajusta
  el sincronizador o el .env).
- «📝 Auditoría»: el visor salió, pero el REGISTRO se sigue escribiendo
  en cada acción (siempre auditable en la base de datos).
- «💱 Monedas»: el diagnóstico vive en `scripts/costs_report.py --coins`.

**«Catálogo» y «Precios» eran lo mismo a ojos del dueño — ahora UNA
sección: «🛒 Productos y precios»:**
- La lista de productos (mi costo + mi precio de venta) y el ajuste del
  precio automático (recargo global, comisiones, beneficio mínimo, suelo)
  conviven en la misma pantalla («🧮 Precio automático»).
- El dashboard vuelve a mostrar el modo del proveedor (SIMULADO/catálogo
  DEMO vs comercial) — antes escondido en Mantenimiento.

**Panel final:** Dashboard · Alertas · Productos y precios · Clientes +
Aprovisionamiento y Credenciales directos. Nada más.

**Pruebas:** 242 passed + 1 skipped (mismo total: export/monedas/auditoría
de panel pasan a CLI/servicio; el diagnóstico de monedas se prueba vía
script y servicio).

## [1.6.4] — 2026-12-01

Precio de venta DIRECTO por producto (mi costo + mi precio) y panel más simple.

**Mi costo y mi precio (lo pedido):**
- El Catálogo del panel muestra ahora, por producto: MI costo (lo que me
  cuesta, verificado contra el proveedor) y MI precio de venta — el directo
  del dueño o el automático del recargo vigente, SIEMPRE recalculado en el
  render (rotativo). Si vendes por debajo del costo: marca ⚠️.
- «💰 Precio» por producto: el dueño fija su precio de venta en USD por
  unidad (ej. 0.90) sin porcentajes mentales. «quitar» vuelve al
  automático (costo + recargo global).
- El precio directo es EXACTO: ni recargo, ni comisiones, ni suelo, ni
  umbral de beneficio lo mueven — lo que fija el dueño es lo que paga el
  cliente por unidad (cantidad × precio).
- La ficha del producto del CLIENTE muestra ya el precio por unidad
  ($X.XX/GB) junto al mínimo y al máximo, calculado EN CADA render: cambiar
  el precio en el panel se refleja al instante (rotativo, no estático).

**Funciones innecesarias eliminadas:**
- «Recargo %» por producto: código muerto — markup_override_percent NUNCA
  afectó a los precios (el motor solo leía pricing_rules). Sustituido por
  el precio directo (DROP de la columna, migración 0003).
- «Regla por categoría» fuera del panel: el control de precio queda en UN
  recargo global + precio directo por producto (el motor sigue honrando
  reglas existentes por compatibilidad).
- El precio público del proveedor sale de la lista del Catálogo (vive en
  el Informe de costos); fuera la línea de idempotencia de pedidos.

**Migración:** 0003 — products.price_override_cents (INTEGER NULL) y DROP
de products.markup_override_percent.

**Pruebas:** 242 passed + 1 skipped (238 + 4 nuevas: ficha con precio
rotativo, precio exacto en cotización, venta bajo costo marcada ⚠️, panel
sin funciones muertas).

## [1.6.3] — 2026-12-01

Estilo «caja» (el diseño pedido, mejorado) y panel de administración a un
clic.

**Estilo «caja» (╭───✦ … ╰───✦):**
- Bienvenida con saludo personal («👋 Hola, {nombre}»), tarjeta de ventajas
  y CTA única; el pie «⭐️ Contacto» aparece solo si hay contacto
  configurado. /help repite exactamente la misma pantalla.
- Helpers box()/SEP en el sistema de diseño; las tarjetas se usan en
  pantallas de campos fijos (dashboard, fichas, configuración).

**Panel admin — más fácil de usar:**
- /admin abre DIRECTO el dashboard: fuera la pantalla-título que solo
  repetía los nombres de los botones. Todas las secciones a un clic.
- «Alertas» con badge de pendientes («🚨 Alertas · 2») y tarjeta-resumen
  de las cuatro colas (revisión, tickets, abuso, pagos antiguos sin
  confirmar).
- Dashboard en tres tarjetas (resumen del negocio, estado, pendiente) sin
  duplicar datos que ya viven en Mantenimiento/Catálogo (monedas, modo,
  sandbox, retirados).
- Fuera ruido: botón de sincronizar duplicado en Mantenimiento (vive solo
  en Catálogo), línea de idempotencia del pedido, motivo de suspensión
  cuando el cliente está activo.
- Fichas (cliente, pedido en revisión, ticket, reporte) en tarjetas caja;
  botones de cola con prefijo (🔍/🛟/🚩) para distinguirlas de un vistazo.

**Intacto:** todos los flujos funcionales (precios, catálogo, verificación
de costos, clientes, alertas, mantenimiento, exportaciones, auditoría),
controles comerciales y de seguridad. Sin migraciones.

**Pruebas:** 238 passed + 1 skipped (234 + 4 nuevas de v1.6.3: /admin
directo al dashboard, badge de alertas, bienvenida personal con caja,
sincronizar sin duplicar).

## [1.6.2] — 2026-12-01

Rediseño limpio de la interfaz: profesional, moderna y fácil de usar.
Quedan fuera las pantallas que no aporta valor al cliente.

**Fuera (según lo pedido):**
- Pantalla de **términos y condiciones** y TODA su presencia en la interfaz
  (botón «Ver condiciones», mención en la cotización, etiqueta del soporte).
  El pedido sigue registrando su sello interno de versión de condiciones
  (auditoría interna, invisible en la UI).
- **Soporte por medio del bot**: sin pantalla de Soporte y sin botones de
  soporte en el menú y en la factura. Lo único que queda (solo si
  `SUPPORT_USERNAME` está configurado) es un botón directo
  «✉️ Contacto» en el menú principal que abre el chat de Telegram.
- El tecnicismo **«incidente»** de los mensajes del cliente («Algo salió
  mal. Inténtalo de nuevo en unos minutos.»). El panel de administración
  pasa a llamar «🚨 Alertas» a la sección de incidencias (mismo
  funcionamiento: pedidos en revisión, tickets históricos, reportes y
  obsoletos).

**Diseño:**
- Menú del cliente: 3 acciones claras (🛒 Comprar proxies, 📦 Mis proxies,
  📋 Mis pedidos) + «✉️ Contacto» solo si hay contacto; máx. 2 por fila.
- Bienvenida limpia: marca, propuesta de valor («Proxies premium · pago en
  criptomonedas») y siguiente paso.
- Cotización = resumen natural del checkout (producto, cantidad, país,
  periodo, total) con confirmación directa «✓ Confirmar pedido».
- Factura alojada de v1.6.0 conservada íntegra (solo sin el botón de
  soporte, que ya no existe).

**Intacto:** flujo comercial, pagos/facturas NOWPayments, entrega,
controles comerciales (pre-activación, saldo del proveedor, revisión
administrativa), panel de administración funcional. Sin migraciones.

**Pruebas:** 234 passed + 1 skipped (229 + 5 nuevas de v1.6.2: menú limpio
con y sin contacto, flujo de compra sin condiciones con sello interno,
textos sin «incidente» y sin módulos TERMS/SUPPORT, sección «Alertas»).

## [1.6.1] — 2026-12-01

BUG de factura NOWPayments: HTTP 400 real en producción al crear la
factura («fixed_rate is not allowed»).

**Causa raíz (contrastado con la documentación oficial de Create Invoice):**
el cuerpo de POST /v1/invoice enviaba el campo `fixed_rate`, que NO existe
en ese endpoint. Los campos oficiales son: `price_amount` (requerido),
`price_currency` (requerido), `pay_currency` (opcional), `ipn_callback_url`
(opcional), `order_id`, `order_description`, `success_url`, `cancel_url`,
`partially_paid_url`, `is_fixed_rate`, `is_fee_paid_by_user` (todos
opcionales). Tampoco se envía `is_fixed_rate` deliberadamente: su tasa
congelada vence a los 10 minutos y la criptomoneda aquí se elige en la
página de la factura. Mismo defecto latente corregido en `create_payment`
(POST /v1/payment tampoco documenta `fixed_rate`).

**Correcciones:**
- Cuerpo de Create Invoice con SOLO campos oficiales (sin `fixed_rate`):
  sin 400; los opcionales no configurados no viajan (la API real rechaza
  valores vacíos).
- Notificador: envía TEXTO PLANO. Las 5 notificaciones que llevaban `<b>`
  (alerta de factura rechazada, pago en estado intermedio, pago parcial,
  pedido completado, reembolso) mostraban las etiquetas literalmente; el
  contrato «sin HTML» queda documentado en el notificador y blindado con
  un escaneo estático en la suite.
- HTTP 4xx de la pasarela = SOLICITUD inválida (nueva `PaymentRequestError`),
  no «pasarela no disponible»: el cliente recibe «🚫 La pasarela de pagos
  rechazó la solicitud de pago…» y el administrador la causa exacta
  («HTTP 400 … fixed_rate is not allowed»). 401/403 (autenticación) y
  caídas de red/5xx conservan sus mensajes existentes.
- Pruebas de regresión (4 nuevas, sin cobros reales — transporte mock sobre
  el cliente REAL, sin red): reproducción exacta del HTTP 400 observado +
  contrato del cuerpo (solo campos oficiales, sin `fixed_rate`, sin
  `pay_currency`), opcionales omitidos sin viajar, flujo completo con el
  400 (mensaje de solicitud inválida ≠ pasarela caída, alerta admin con
  causa exacta y sin `<b>`, pedido cancelado y nada cobrado) y escaneo
  estático de notificaciones sin HTML.
- Diseño de factura alojada de v1.6.0, controles comerciales, gates de
  pre-activación, saldo del proveedor y revisión administrativa intactos.
  Sin migraciones.
- Suite: **229 passed + 1 skipped** (225 existentes + 4 nuevas).

## [1.6.0] — 2026-12-01

Experiencia de pago con un solo formato: FACTURA ALOJADA de NOWPayments.
Consultada la documentación oficial (colección API oficial de NOWPayments,
documenter.getpostman.com/view/7907941/2s93JusNJt) para confirmar
compatibilidad con la infraestructura actual.

**Compatibilidad confirmada (API oficial):**
- `POST /v1/invoice`: `pay_currency` es OPCIONAL («If not specified, can be
  chosen on the invoice_url») y `ipn_callback_url` también; la respuesta
  incluye `invoice_url`, el enlace individual de pago. → Factura alojada
  SIEMPRE, con o sin dominio público.
- `GET /v1/payment/?invoiceId={id}`: parámetro oficial `invoiceId`
  («filtering payments by certain invoice ID»). → El pago de una factura se
  puede DESCUBRIR y verificar por consulta SIN IPN. (GET /v1/invoice/{id}
  sigue sin existir — v1.2.0, 404 verificado en ambos entornos.)

**Limitación real identificada (documentada antes de implementar):**
- Sin `PUBLIC_BASE_URL` no hay IPN (webhook push de NOWPayments): la
  confirmación del pago llega al pulsar «🔄 Ya pagué» o en la conciliación
  periódica (`RECONCILE_INTERVAL_MINUTES`), no en el instante. En el VPS de
  producción con dominio público el IPN firmado sigue completando pedidos
  automáticamente. Si la API rechazase el listado por factura, «Ya pagué»
  muestra la nota «Todavía no consta actividad de pago» sin excepciones.

**Cambios:**
- Factura alojada SIEMPRE con enlace individual + botón «💳 Pagar ahora»
  (antes: sin dominio público el bot emitía pagos directos con dirección de
  wallet e instrucciones de transferencia dentro de Telegram — eliminado).
- ELIMINADO el selector interno de criptomonedas (pantalla, teclado, FSM y
  control de importe mínimo por moneda): la criptomoneda se elige en la
  página de NOWPayments; los diagnósticos de monedas del comercio quedan
  en Mantenimiento → Monedas (admin).
- Verificación sin IPN: «Ya pagué» y el conciliador periódico descubren el
  pago por `GET /payment/?invoiceId=…` y aplican el estado con la
  verificación oficial `GET /payment/{payment_id}`.
- Cliente NOWPayments: nuevo `list_payments_by_invoice` (solo lectura,
  añadido a la lista blanca de endpoints autorizados).
- Rediseño v1.5.0 intacto: menú minimal, factura estilo BotUlp, soporte
  directo, condiciones al aceptar, «Cambiar plan». Controles comerciales,
  gates de pre-activación, saldo del proveedor, revisión administrativa y
  anti-abuso intactos. Sin migraciones, sin tocar precios, pedidos
  históricos, credenciales ni volúmenes.
- Suite: **225 passed + 1 skipped** (218 adaptadas + 7 regresiones nuevas
  de v1.6.0: factura alojada con y sin dominio, sin direcciones/selectores,
  descubrimiento por invoiceId en «Ya pagué» y conciliador, API caída sin
  crash, callbacks obsoletos de moneda, IPN intacto).

## [1.5.0] — 2026-12-01

Rediseño integral de la experiencia de usuario (estilo BotUlp, identidad
HacheProxy): menú minimal, factura de pago comercial, soporte directo y
auditoría de navegación completa.

- **Factura de pago (estilo BotUlp)**: mensaje «💳 Factura de pago» con
  📦 Producto · 📊 Cantidad · 💰 Importe (USD) + «El pago será verificado
  antes de procesar tu pedido.» y el pedido al pie. Distribución de botones:
  💳 Pagar ahora (URL de la factura alojada) / 🔄 Ya pagué | 🔁 Cambiar plan /
  ❌ Cancelar pago / 📞 Soporte / « Volver al menú. En pago directo (sin
  dominio público) los datos de pago (moneda, dirección, importe exacto en
  cripto) van en el propio mensaje y no hay botón URL.
- **Menú del cliente minimal**: solo 🛒 Comprar proxies · 📦 Mis proxies ·
  📋 Mis pedidos · 📞 Soporte. El panel de administración sigue siendo
  exclusivo de administradores (y un callback de admin fabricado por un
  cliente no abre nada).
- **Eliminado de la interfaz**: la guía de uso (y su botón y pantalla), el
  botón de términos del menú principal (las condiciones se consultan al
  aceptar la cotización y desde Soporte), la pantalla «Mi cuenta», la
  pantalla «Pagos y facturas» (duplicada de Mis pedidos: cada pedido lleva
  su verificación), los enlaces cruzados redundantes, la bienvenida larga
  (ahora tres líneas) y los datos técnicos en pantallas de cliente
  (recargos, comisiones estimadas e ids del proveedor: la cotización
  muestra producto/cantidad/país/periodo/total y la factura el NOMBRE
  comercial del producto, nunca «residential-lite»).
- **Soporte directo, sin tickets**: pantalla con botón URL al contacto
  oficial (`SUPPORT_USERNAME`), canal de 🚩 abuso/reclamaciones y
  condiciones. Sin `SUPPORT_USERNAME`: aviso honesto (sin datos ficticios)
  y alerta al administrador. Los tickets históricos se CONSERVAN en la base
  de datos (sin migraciones) y siguen visibles en el panel (Incidencias).
- **Auditoría de navegación**: salida al menú desde la pantalla de periodos
  (única pantalla del flujo sin retorno directo), etiquetas unificadas
  («« Volver al menú» en todas partes, «Cancelar compra», «Cancelar pago»),
  sin navegación circular ni botones muertos; los callbacks de versiones
  anteriores (guide/account/payments/new_ticket) no rompen nada (regresión).
- **Cotización**: «Ver condiciones» desde el resumen SIN limpiar la
  selección: «Acepto» en el mensaje anterior sigue siendo válido.
- **Cambiar plan**: cancela el pedido pendiente (sin cobro) y vuelve al
  catálogo; el flujo queda inmediatamente reutilizable.
- **Sin cambios de fondo**: precios comerciales intactos, pedidos históricos
  intactos, controles financieros/abuso/aprovisionamiento intactos, sin
  migraciones, sin tocar credenciales ni volúmenes.
- Suite: **218 passed + 1 skipped** (205 adaptadas + 13 regresiones nuevas
  de v1.5.0; la omitida sigue siendo la de PostgreSQL real).

## [1.4.1] — 2026-11-30

Corrección del parser de NOWPayments sobre la respuesta REAL autenticada de
`GET /merchant/coins` (producción del socio):

    {"selectedCurrencies": ["TRVL", "USDCARC20", "CHIPARB", "USDTOPBNB",
     "GBSC", "KTABASE", "ASTERBSC", "OKB", "USDTARC20"]}

- **Causa**: el extractor solo reconocía `currencies`/`coins`/array plano;
  `selectedCurrencies` (la forma real del comercio) producía «objeto sin lista
  de monedas reconocible» → el comercio quedaba sin monedas.
- **Parser**: `selectedCurrencies` reconocido junto a las demás formas reales
  (preferencia oficial: `currencies` > `selectedCurrencies` > `coins`; array
  plano; objetos {currency|code} por elemento; recorte de espacios).
- **Normalización de caja sin perder la red**: todo se normaliza a
  minúsculas — la convención EXCLUSIVA de la API, verificada en vivo contra
  `GET /v1/currencies` (186 monedas, 100% minúsculas; canónicas confirmadas:
  usdcarc20, usdtarc20, chiparb, asterbsc, okb). La red del sufijo sobrevive:
  `USDCARC20` → `usdcarc20` → «USDC (ARC20)»; `USDTOPBNB` → `usdtopbnb` →
  «USDT (opBNB)». Redes nuevas etiquetadas: ARC20 y opBNB.
- **Causas de fallo DISTINTAS**: nueva `NpParseError` (la API respondió pero
  la forma no se entendió — cita las claves recibidas) ≠ error HTTP
  (401/403 = autenticación/entorno) ≠ error de red ≠ lista realmente vacía.
  El diagnóstico (`Mantenimiento → Monedas`) clasifica las cinco causas y
  NUNCA informa «0 monedas» ante un error de lectura: `count` queda `None`
  (monedas ILEGIBLES, no inexistentes) y la vista lo explicita.
- **Producto pendiente de verificar**: la causa queda persistida POR PRODUCTO
  (`meta.cost_verification_error`) y el «Informe de costos» la muestra
  («⚠️ Error de verificación: …») junto al nombre del producto. Además la
  verificación reintenta con las consultas oficiales cuando el price door
  falla: reintento con país/periodo (forma mal clasificada) y, para productos
  por dirección sin USA a la venta, `GET /products/{id}/options` → primer
  país disponible → cotización con ese país. Al verificarse, la causa se
  limpia. Todo de solo lectura (GET).
- **Verificación del informe completo de costos**: regresión end-to-end del
  informe (catálogo mock íntegro: verificados con yourCostCents/listCents,
  variaciones país/periodo del price-list, retirados/aparcados con su estado
  real, ningún $0.00 inventado) y del script `scripts/costs_report.py
  --coins` con la lista real (9 monedas, redes identificadas, sin secretos).
- Controles intactos: sin pagos, pedidos ni cambios de configuración
  compartida (BotUlp); aprovisionamiento y controles de abuso sin tocar.
- Suite: **204 passed + 1 skipped** (las 189 anteriores + 15 regresiones
  nuevas con el JSON real; la omitida sigue siendo la de PostgreSQL real).

## [1.4.0] — 2026-11-30

Corrección integral de errores comerciales (BUG-01…BUG-06). Documentación
oficial auditada en vivo: spec OpenAPI de HProxy + docs de products/reseller;
respuestas reales de NOWPayments (/currencies público, /merchant/coins y
/min-amount sin clave → 403 INVALID_API_KEY con forma exacta documentada).

- **BUG-01 — costos a $0.00**: causa raíz: el parser buscaba `yourCostCents`
  en el nivel superior del producto, pero la spec (ProductDto) no define
  NINGÚN campo de coste ahí (el coste viaja en el price door /price,
  /price-list o en el objeto aditivo «price»). Un coste ausente se leía como
  0. Ahora el coste es tri-state (NULL = «Precio pendiente de verificar»,
  jamás 0) y se verifica contra `GET /products/{id}/price` (yourCostCents) al
  arrancar, en el conciliador (máx. cada 12 h) y con el botón «Verificar
  costes». Sin coste verificado no hay venta ni cotización: nunca más $0.00.
  Distingue precio unitario (unitPriceCents) de total (amountCents).
  Migración 0002 (SQLite/PostgreSQL): cost_cents NULLABLE (los ceros
  heredados → NULL), columnas state/list_cents/cost_verified_at.
- **BUG-02 — informe de costos**: «Catálogo → Informe de costos» (solo
  lectura): nombre, identificador, unidad, coste de revendedor (yourCostCents),
  precio público del proveedor (listCents), cantidades mín/máx/permitidas,
  disponibilidad, estado y variaciones por país/periodo del price-list
  oficial (partner incluido). Nada se estima. También desde consola:
  `scripts/costs_report.py [--coins] [--json]`.
- **BUG-03 — productos demo retirados**: lo que el proveedor saca del listado
  pasa a estado `retired` (fila conservada — claves foráneas intactas) y
  desaparece del catálogo comercial y del administrativo ordinario
  («Ver retirados» para consultarlos). Estados oficiales distinguidos:
  active/parked/retired. Catálogo admin paginado con TOTAL real
  («N productos (página X/Y)») — antes solo los primeros 12. allowedQuantities
  (tamaños de pack oficiales) respetados al validar cantidades.
- **BUG-04 — monedas de NOWPayments**: causa raíz: `_request` envolvía las
  respuestas tipo array en `{"raw": [...]}`, volviendo muerto el fallback de
  lista plana, y el catch silencioso convertía CUALQUIER error en «lista
  vacía». Ahora: el JSON se devuelve tal cual; la extracción tolera las formas
  reales ({"currencies": [...]}, array plano, objetos {currency|code}); una
  forma desconocida lanza NpError; una lista vacía es un vacío real.
  Diagnóstico nuevo «Mantenimiento → Monedas»: contrasta monedas del comercio
  (GET /merchant/coins), monedas generales (GET /currencies, público — verificado
  en vivo) y monedas de la tienda, y distingue vacío real (instrucción Coin
  settings) de error HTTP o de red. El callejón sin monedas avisa al admin
  con la causa exacta. El bot NUNCA cambia ajustes de la cuenta compartida.
- **BUG-05 — mínimos y precisión**: el importe de factura se cuantiza con
  Decimal a 2 decimales exactos (12345c → 123.45, sin ruido binario); el
  mínimo de la pasarela se compara en USD vía decimal_to_cents (nunca contra
  la cantidad en cripto) y el mensaje muestra pedido y mínimo; los botones y
  la factura identifican moneda Y red (usdtbsc → «USDT (BSC (BEP20))») sin
  transformar el identificador que viaja a la API; la factura distingue
  importe en USD de cantidad en cripto y aclara qué pasa con un pago por
  debajo del mínimo (revisión, nunca entrega).
- **BUG-06 — pedidos antiguos**: «Incidencias» lista los awaiting_payment de
  más de 2 h con botón «Cancelar obsoleto» por pedido: cancela SOLO pedidos
  sin pago verificado, con auditoría completa (order.cancelled +
  order.obsolete_cleanup). Nada pagado se toca; el vencido sigue expirando
  solo como antes.
- **Consistencia financiera**: cada factura reserva su coste contra el saldo
  del proveedor (pedidos abiertos awaiting_payment/paid/processing/review);
  se emite solo si `saldo − reservado ≥ coste`. Un saldo de $3 ya no puede
  comprometerse dos veces; las reservas se liberan al cancelar/expirar/completar.
- **Panel**: Dashboard y Mantenimiento muestran productos disponibles / a la
  venta / con precio pendiente / retirados, monedas habilitadas, pedidos en
  revisión e ingresos/costos/beneficios diferenciados — solo datos reales.
- Mocks fieles a la API real (fue la causa de que BUG-01 no se detectara):
  /products sin coste en el nivel superior, /price con forma de clave de
  reventa, /price-list con 400 no_price_list en productos por GB/tier,
  monedas con las formas reales y perillas (vacío/error/red caída/retirados).
- Suite: 189 pruebas (163 anteriores + 26 regresiones nuevas), 1 omitida
  (PostgreSQL real: TEST_POSTGRES_URL). Migración 0002 validada con round-trip
  real de alembic. Credenciales, .env, claves, PostgreSQL y volúmenes intactos.

## [1.3.1] — 2026-11-30

Correcciones para producción: la tienda no cobra lo que no puede respaldar.

- **Sin facturas sin respaldo del proveedor**: antes de emitir cualquier
  factura se verifica el saldo REAL del revendedor contra HProxy (GET del
  proveedor; la caché del panel se actualiza con el valor verificado). Si el
  saldo no cubre el costo cotizado del pedido — o no se pudo verificar — no
  se genera factura: nada se cobra que no se pueda aprovisionar. Cada bloqueo
  queda en auditoría (`payment.blocked_provider_balance`) y alerta al admin
  una sola vez (deduplicada; el conciliador la rearma al recuperarse el
  saldo). La red de seguridad del 402 en aprovisionamiento (saldo agotado
  entre factura y pago) sigue intacta: pedido a revisión y alerta.
- **Pre-activación sin pagos reales**: con `LIVE_ORDERS_ENABLED=false` no se
  acepta ningún pago. El checkout se corta antes de crear el pedido y el
  servicio rechaza toda factura aunque se le llame directo (defensa en
  profundidad). El aviso al cliente es honesto: la tienda aún no acepta
  pagos (antes prometía que «el pago queda registrado», que ya no ocurre).
  El catálogo sigue consultable con precios reales y lleva el aviso de
  pre-activación ya en la pantalla de categorías.
- **Catálogo comercial sin datos ficticios**: eliminada la etiqueta
  «Catálogo DEMO» del catálogo de cliente (rama muerta desde v1.3.0: la app
  ya no arranca en modo simulado); la pantalla muestra solo información
  real. El etiquetado del proveedor simulado se conserva solo como
  diagnóstico del panel de administración en el entorno de pruebas.
- Credenciales, `.env`, claves de cifrado, PostgreSQL y volúmenes: intactos
  (sin migraciones nuevas en esta versión; `scripts/update.sh` no los toca).
- Suite: 163 pruebas (4 nuevas de guardas comerciales; el test de saldo
  insuficiente cubre ahora las dos capas), 1 omitida (PostgreSQL real).

## [1.3.0] — 2026-11-30

Preparación definitiva para producción: separación total de simuladores.

- **Arranque solo con integraciones reales**: si `HPROXY_API_MODE` no es
  `live` o faltan `HPROXY_API_KEY` / `NOWPAYMENTS_API_KEY`, el proceso se niega
  a arrancar. El entorno comercial ya no tiene respaldo simulado bajo ninguna
  condición (antes: fallback silencioso a catálogo, facturas y saldos
  ficticios). Los simuladores quedan únicamente en las pruebas automatizadas.
- **Arranque verificado (solo lectura)**: al iniciar, el saldo del proveedor
  se invalida y se re-verifica contra el proveedor real (si no responde,
  muestra «—») y el catálogo se sincroniza de inmediato: todo producto que el
  proveedor real no respalda (restos del catálogo demo) queda fuera de venta
  sin esperar la ventana de 12 h del conciliador. Si el proveedor no responde
  al arrancar, el menú comercial queda vacío antes que ofrecer algo sin
  verificar (el conciliador lo recupera cada ciclo). Los productos nuevos
  siguen llegando deshabilitados (aprobación del administrador).
- **Menú comercial sin referencias ficticias**: eliminado el aviso de «modo
  demostración» de `/start` (ya inalcanzable) y su texto; el menú muestra
  exclusivamente información verificada.
- Aviso adelantado en `validate_runtime()` de producción con simuladores o sin
  clave de NOWPayments.
- Revisión verificada (sin cambios necesarios) de conciliación, facturación,
  cancelaciones e idempotencia: transiciones atómicas, IPN firmado con
  deduplicación, re-verificación por `GET /payment/{id}`, pago parcial a
  revisión, `Idempotency-Key` estable en el proveedor, reversión de crédito en
  reembolsos; en modo live la cotización del proveedor es obligatoria y sin
  importe reconocido el pedido pasa a revisión (el cliente real nunca devuelve
  cotizaciones sin importe).
- `LIVE_ORDERS_ENABLED` sigue desactivado por defecto y sin autoactivación;
  no se tocan credenciales, `.env`, claves de cifrado ni volúmenes.
- Suite: 159 pruebas (5 nuevas regresiones v1.3.0), 1 omitida (PostgreSQL real).

## [1.2.1] — 2026-11-30

- Corregido un callejón sin salida en la primera compra sin dominio: sin lista
  de monedas configurada (valor por defecto de la tienda) y sin
  `PUBLIC_BASE_URL`, el selector de moneda no aparecía y el pago directo no
  podía completarse. Ahora se ofrecen las monedas del comercio consultando la
  pasarela (`GET /merchant/coins`, solo lectura), también al reintentar tras un
  importe mínimo o una moneda obligatoria. Regresión incluida (suite: 154).

## [1.2.0] — 2026-11-30

Preparación integral para el lanzamiento comercial. Auditoría EXHAUSTIVA
contra la documentación oficial de ambos proveedores (con sondas reales de
solo lectura, sin claves) que resolvió definitivamente los 403/404 y
descubrió y corrigió desalineaciones de dinero e idempotencia. Suite:
**132 → 153 pruebas** (sin eliminar ninguna; 1 aserción reescrita a la
realidad de la API y 2 adaptadas al nuevo diagnóstico).

### Resuelto definitivamente: 403 y 404 de NOWPayments (evidencia real)
- **404 «Endpoint not found» (dos causas, ambas corregidas)**: sondas reales
  contra ambos hosts confirmaron que `GET /v1/merchant/crypto-currencies` NO
  existe (la ruta oficial es **`GET /v1/merchant/coins`** — era el 404 del
  botón «Probar credenciales») y que **`GET /v1/invoice/{id}` NO existe** (el
  cliente lo usaba como vía de verificación). Fuentes: artículo oficial
  «API and endpoint description» (nowpayments.zendesk.com) + colección
  oficial de Postman + verificación directa (401/403 = existe protegido;
  404 = no existe).
- **403 «Invalid api key»**: la correspondencia clave↔entorno se diagnostica
  ahora con sondeo real: «Probar credenciales» prueba la misma clave contra
  sandbox Y producción (GET de solo lectura) y da la recomendación exacta
  («la clave NO funciona contra sandbox pero SÍ contra producción: pon
  NOWPAYMENTS_SANDBOX=false») sin exponer jamás la clave.
- **Verificación fiel a la API real**: el IPN asocia el `payment_id` al pago
  antes de verificar; la verificación usa exclusivamente `GET /payment/{id}`
  (endpoint real). El mock ya no implementa el endpoint fantasma: la suite
  ahora ejercita los flujos que existen de verdad.

### Añadido: operación comercial SIN dominio (PUBLIC_BASE_URL opcional)
- **Pagos directos (`POST /v1/payment`, endpoint oficial)**: sin
  PUBLIC_BASE_URL (sin dominio público no hay IPN y una factura alojada
  jamás revelaría su payment_id), el bot emite un pago directo con dirección
  fija e importe exacto, elegible en la moneda que el cliente escoge.
  Devuelve `payment_id` consultable: **la conciliación funciona sin dominio
  ni webhooks** (botón «Verificar pago» + conciliador periódico, incluida la
  recuperación tras reinicios). «Moneda automática» se oculta y se exige
  moneda explícita en ese modo (`CurrencyRequiredError` con teclado de
  reintento). Con dominio: facturas alojadas + IPN firmado como hasta ahora.
- HTTPS solo exigido si se configura PUBLIC_BASE_URL (requisito de los
  webhooks de NOWPayments); documentado en `.env.example`.

### Corregido (auditoría contra la spec oficial de HProxy)
- **Deriva de costo contra el precio CORRECTO**: la comprobación de deriva en
  aprovisionamiento pedía la cotización CON la cabecera del cliente final —
  según la spec oficial eso devuelve NUESTRA lista minorista, no el costo
  acordado del socio. Ahora se consulta SIN cabecera (costo real) y el cargo
  contable usa `chargeCents` (cargo real al monedero) con preferencia sobre
  `amountCents`.
- **Idempotencia del crédito del cliente**: un reintento de
  `PUT /customer/credit` con el mismo `request_id` responde 409
  `already_applied` (= ya aplicado, éxito según la spec) y antes se
  interpretaba como error y mandaba el pedido a revisión. Ahora es éxito
  idempotente.
- **Vocabulario público de estados del proveedor**: `underpaid` avisa sin
  bloquear; `review`/`refunded` van a revisión; `price_changed` (409, nada
  cobrado) detiene con re-cotización; familia 402 completa
  (`insufficient_balance`, `key_spend_cap_reached`…); eliminado el código
  inventado `ip_not_allowed`.
- **Alineación de esquemas oficiales**: `unitPriceCents`,
  `dataGbTotal/dataGbRemaining`, formas `gateway_gb|gateway_time|addresses|
  addresses_mobile`, `minQuantity/maxQuantity` y `allowedQuantities`
  (mín/máx se ajustan a los packs reales).

### Añadido: puertas comerciales y separación demo/comercial
- **`botShelf` (campo oficial)**: los productos fuera del estante del bot de
  Telegram no se venden aquí (el sincronizador los marca no disponibles).
- **Cotización live OBLIGATORIA en modo live**: si el proveedor no cotiza, no
  se vende — nunca se cae al costo sincronizado (posiblemente obsoleto o
  demo) mientras el proveedor está caído.
- **Pre-vuelo comercial al activar el gate (producción)**: activar
  `LIVE_ORDERS_ENABLED` exige pasar comprobaciones de SOLO LECTURA:
  pasarela autenticada (ruta oficial), clave de HProxy verificada en vivo
  (`GET /me` con scopes) y modo live. Si algo falla, el gate no se activa y
  se muestran los bloqueos.
- **Etiquetas demo/comercial**: catálogo DEMO señalado en pantalla cuando el
  proveedor está simulado; mantenimiento distingue saldo SIMULADO del saldo
  COMERCIAL (y muestra el entorno NOWPayments con su URL).
- **«Probar credenciales» corregido y ampliado**: ruta oficial
  `/merchant/coins`, sondeo de ambos entornos con recomendación, HProxy con
  `GET /me` (scopes `buy`/`act_as_reseller_customer` + saldo comercial),
  incluso con el proveedor en modo mock si hay clave real configurada.
  Nunca se muestran valores de claves.
- **Informe y requisitos**: `docs/lanzamiento-comercial.md` ampliado con la
  auditoría oficial (sección 5) y los requisitos actualizados (dominio
  opcional); informe de entrega `docs/informe-v1.2.0.md`.

### Validación
- Suite: 153 passed + 1 skipped (0 errores). Las 132 de v1.1.1 se mantienen;
  21 regresiones nuevas cubren: pago directo sin dominio (flujo completo +
  recuperación por conciliador), moneda obligatoria sin dominio, botShelf,
  pre-vuelo del gate (bloqueo y paso), cotización live obligatoria,
  pantallas demo/comercial, sondeo de ambos entornos con recomendación, y 12
  unidades del cliente HProxy contra los esquemas oficiales (transportes
  simulados, sin red) + precisión monetaria (HALF_UP, absorción de
  comisiones).
- Sin migraciones ni cambios de esquema: `scripts/update.sh` compatible.
- `.env`, `NOWPAYMENTS_IPN_SECRET`, PostgreSQL, claves de cifrado y
  volúmenes: sin cambios.

## [1.1.1] — 2026-11-30

Investigación y corrección del incidente real «**NOWPayments 403 en
POST /invoice: Invalid api key**» + auditoría de preparación comercial.
Suite: **122 → 132 pruebas** (sin eliminar ninguna).

### Causa raíz del 403 (no era una clave inválida)
- **ERROR-403 — desajuste clave↔entorno, no una clave rota.** NOWPayments
  mantiene sandbox (`api-sandbox.nowpayments.io`) y producción
  (`api.nowpayments.io`) como entornos SEPARADOS con credenciales propias
  (la colección oficial de Postman de NOWPayments mantiene colecciones
  separadas «NOWPayments API» y «NOWPayments API Sandbox», y la clave se
  genera en el panel asociada a un entorno). La clave usada se creó en el
  panel comercial (producción), pero el bot apuntaba al entorno sandbox
  (`NOWPAYMENTS_SANDBOX=true`, valor por defecto del instalador para
  pruebas): la clave no existe en el sandbox y la pasarela responde
  `403 Invalid api key` aunque sea válida en producción.
  - **Corrección operativa (tu `.env`)**: `NOWPAYMENTS_SANDBOX=false`. No se
    ha modificado el `.env` de la VPS; `.env.example` documenta ahora la
    regla entorno↔clave donde se configura.

### Corregido
- **Un 403 ya no deja pedidos colgados ni mensajes crípticos.** Antes, si la
  factura no se podía crear, el pedido quedaba en `awaiting_payment` sin
  factura (ocupaba el límite de pedidos abiertos y no tenía salida) y el
  cliente veía «Ocurrió un error inesperado». Ahora: el pedido se cancela
  (transición atómica + `order.aborted_invoice_failure` en auditoría), el
  cliente recibe «La pasarela de pagos no está disponible… tu pedido quedó
  cancelado y no se ha cobrado nada», puede reintentar de inmediato, y el
  admin recibe un diagnóstico técnico sanitizado (HTTP, entorno
  configurado, pista de corrección, número de pedido) **sin ninguna
  credencial** (`PaymentAuthError` nueva para 401/403; el resto de rechazos
  de la pasarela siguen la misma regla).
- **Aislamiento entre proyectos que comparten el IPN Secret**: un IPN con
  firma válida pero factura ajena (de otro proyecto) se registra como
  `unknown_payment` y se ignora sin tocar pedidos, contabilidad ni
  notificaciones. `NOWPAYMENTS_IPN_SECRET` no se modifica ni se regenera.

### Añadido
- **«Probar credenciales» (solo lectura) en /admin → Mantenimiento**:
  valida pasarela NOWPayments y proveedor HProxy contra endpoints GET
  autenticados (no crea facturas, pagos ni pedidos), muestra el entorno
  configurado con su URL base y, ante un 401/403, la pista del desajuste.
  Los valores de las claves nunca se muestran (solo «configurada»).
- **Puerta comercial**: en producción, `LIVE_ORDERS_ENABLED=true` exige
  proveedor HProxy en modo live con clave y pasarela real: **los precios
  simulados nunca se usan en ventas reales** (`CommercialGateError`); en
  desarrollo el mismo caso se registra como aviso. Activar el gate con
  simulaciones avisa desde el propio panel.
- **Diagnóstico de entorno visible siempre**: el arranque registra
  «NOWPayments: cliente REAL · entorno=sandbox|producción (URL…)» y
  `validate_runtime()` avisa de la regla clave↔entorno siempre que hay
  clave configurada. `Settings.nowpayments_environment` (etiqueta legible).
- **`docs/lanzamiento-comercial.md`**: requisitos pendientes para la
  apertura (entorno, claves, HTTPS+token de IPN, prueba en sandbox antes
  del gate), aislamiento con el proyecto hermano y auditoría de controles
  (autorización, abuso, suspensión, idempotencia, precios, mínimos,
  estados de pago) con su prueba correspondiente.
- **Regresiones (10 pruebas nuevas)**: 403 end-to-end (pedido cancelado,
  mensaje claro, reintento inmediato sin bloqueos, alerta admin sanitizada
  sin la clave), selección de entorno por flag, aviso de
  `validate_runtime`, verificación read-only sin efectos colaterales (ni
  en caso OK ni en 403), botón admin de credenciales en sus dos variantes,
  mapeo 401/403 del cliente HTTP a `NpError.status_code` sin exponer la
  clave, IPN ajeno ignorado, y puerta comercial en producción.

### Compatibilidad
- Sin migraciones (esquema intacto): `scripts/update.sh` funciona igual.
- `.env`, `NOWPAYMENTS_IPN_SECRET`, PostgreSQL, claves de cifrado y
  volúmenes: sin cambios. `LIVE_ORDERS_ENABLED` sigue `false` por defecto.

## [1.1.0] — 2026-11-30

Rediseño profesional integral de la interfaz (identidad HacheProxy, navegación
predecible, panel administrativo por categorías) y auditoría exhaustiva con un
**cliente simulado de Telegram que recorre todos los menús pulsando cada
botón**. La auditoría destapó fallos críticos de la 1.0.2 que las pruebas
existentes no cubrían. Suite: **78 → 122 pruebas** (sin eliminar ninguna; 44 nuevas).

### Críticos corregidos (funciones que NO respondían en producción)
- **BUG-125 — `AdminFilter` incompatible con aiogram 3 (panel administrativo
  muerto)**. aiogram invoca los filtros como `filter(event, **data)`, pasando
  por NOMBRE los argumentos declarados. El filtro declaraba
  `__call__(self, event, data)`: `data` nunca llegaba y el filtro lanzaba
  `TypeError` en cuanto Telegram evaluaba cualquier botón del panel (spinner
  eterno; los callbacks `adm:*` y `/admin` no respondían). Las pruebas 1.0.x
  pasaban porque llamaban al filtro directamente con dos argumentos
  posicionales. Corregido a `__call__(self, event, user=None, settings=None)`.
- **BUG-126 — `ValueError` al empaquetar `callback_data` con `:` en el valor:
  flujo de compra per-IP completamente roto**. El teclado de periodos
  empaquetaba `arg="PAIS:DIAS"` y aiogram lo rechaza (`Separator symbol ':'
  can not be used in value`): elegir un país fallaba siempre con excepción
  silenciosa. Codificación interna cambiada a `PAIS.DIAS`.
- **BUG-124 — la aceptación de condiciones NUNCA se guardaba**.
  `users.accept_terms(...)` es una corrutina y se llamaba sin `await`
  (coroutine never awaited): `users.terms_accepted_version` quedaba siempre
  nulo aunque el cliente aceptara. Añadido `await` + regresión en pruebas.
- **BUG-101 — `NameError` en «Recargo» de producto (panel)**: `admin_ops`
  usaba `state` sin declararlo en la firma del handler. Corregido + regresión.
- **BUG-102 — `NameError` en «Suspender» cliente (panel)**: mismo patrón.
  Corregido + regresión (flujo completo suspender → notificar → reactivar).
- **BUG-128 — bucles infinitos en el flujo per-IP**: elegir país volvía a
  mostrar la pantalla de países y elegir periodo volvía a mostrar la de
  periodos; nunca se llegaba al selector de cantidad. Flujo rehecho:
  ficha → país → periodo → cantidad → cotización. Además, «Elegir cantidad»
  de la ficha per-GB saltaba directo a la cotización sin mostrar el selector.

### Corregido (auditoría integral, por hallazgo)
- **BUG-127 — doble respuesta del callback en acciones administrativas**:
  las acciones que re-renderizaban llamándose a sí mismas (toggle de
  catálogo, toggle de comisiones, LIVE_ORDERS, reembolso, reactivación,
  cierre de ticket) respondían el callback DOS veces; Telegram rechaza la
  segunda (`QUERY_ID_INVALID`) y disparaba además el manejador de errores.
  Refactor: `_render_*` separados de la respuesta única del handler.
- **BUG-103** — `pick_period` sin guard de producto inexistente
  (`AttributeError`) y aceptaba periodos no numéricos silenciosamente.
- **BUG-104** — lista de facturas: `TypeError` si un pago no tiene
  `invoice_id` (etiqueta de botón con `None[:12]`).
- **BUG-105** — botón de cantidad con HTML en la etiqueta (`<b>5 GB</b>`
  literal: Telegram no renderiza HTML en botones).
- **BUG-106** — pantallas sin salida: guía, términos, cuenta, soporte,
  auditoría y cancelación de pedido quedaban sin botón de retorno.
- **BUG-107** — `/start` y `/help` no limpiaban el estado FSM: el siguiente
  texto del usuario se lo tragaba el flujo anterior (soporte, cantidad,
  moneda, generación de líneas, entrada de admin).
- **BUG-108** — navegar con «Menú principal» o entre secciones del panel no
  cortaba flujos a medios; un admin a mitad de una entrada de valor dejaba el
  estado `waiting_value` colgado y su siguiente texto se aplicaba como ajuste.
- **BUG-109** — doble clic en «Aceptar» podía crear dos pedidos con dos
  facturas (aiogram procesa updates concurrentemente). NUEVO
  `BusyGuardMiddleware`: un callback en vuelo por usuario; el segundo recibe
  «⏳ Espera a que termine la operación anterior».
- **BUG-110** — selección caducada («La selección expiró») sin salida; ahora
  siempre lleva retorno al menú. Callbacks corruptos/fabricados validados.
- **BUG-111** — entrada manual de cantidad sin capturar `PricingError` /
  `BelowMinProfit`: excepción sin gestionar y spinner eterno.
- **BUG-112** — `SUPPORT_USERNAME` existía en configuración pero jamás se
  mostraba: la pantalla de soporte ofrece ahora contacto directo (`t.me/…`)
  junto al flujo de ticket.
- **BUG-113** — excepciones de handlers sin gestión global. NUEVO
  `app/bot/error_handling.py`: registra con traceback (secretos redactados),
  responde SIEMPRE al usuario (toast o mensaje) y notifica de verdad a los
  administradores; devuelve `True` para que el polling continúe.
- **BUG-114/122** — rate-limit silencioso en callbacks (spinner eterno):
  ahora responde un toast; y el diccionario de usuarios se depura
  periódicamente (crecía sin límite en la RAM de la VPS).
- **BUG-115** — entrada de valores del panel enviaba DOS mensajes (resultado
  + panel genérico) y podía dejar cambios a medias en sesión si el valor
  era inválido; ahora responde UN mensaje con teclado de retorno y hace
  `rollback` en los errores de valor.
- **BUG-116** — historial de generaciones de líneas dentro de la entrega
  crecía sin límite (blob JSON); acotado a las últimas 20.
- **BUG-117** — cancelar un pedido pendiente no mostraba confirmación en
  pantalla ni salida.
- **BUG-118** — marca inconsistente («HJ Proxy Store» / HacheProxy):
  unificada a HacheProxy en bienvenida, descripciones de factura, título de
  la API, logs y metadatos del paquete (`pyproject` → `hacheproxy`).
- **BUG-119** — dashboard con líneas kilométricas ilegibles; reorganizado
  por bloques (Hoy / 7 días / 30 días / Pedidos / Proveedor / Pendiente).
- **BUG-120** — botón «Ver» del historial ejecutaba una verificación contra
  la API sin decirlo; renombrado a «Ver estado».
- **BUG-121** — fábrica de teclado `noop()` sin uso (código muerto).
- **BUG-123** — `<a href="">` posible en la factura (URL vacía rompe el
  render HTML); guard en `fmt_invoice`.
- **BUG-129** — importe mínimo de la cripto elegida dejaba la compra en
  callejón: vuelve a mostrarse la selección de moneda con el aviso.

### Añadido
- **Sistema de diseño HacheProxy** (`app/bot/texts.py` + `keyboards.py`
  rehechos): encabezados uniformes, separación por bloques, emojis
  semánticos sin saturación, máximo 2 botones por fila en menús, retornos
  consistentes («‹ Volver» / «‹‹ Menú principal»), cancelación explícita en
  cada flujo, y marca solo en pantallas de nivel superior.
- **Cliente simulado de Telegram** (`tests/integration/tg_client.py`): pulsa
  botones reales contra el dispatcher completo (middlewares + FSM + BD).
  Cobertura: recorrido de todos los menús de cliente y del panel admin,
  compra per-GB completa, flujo per-IP, doble clic concurrente, usuarios no
  autorizados, usuarios suspendidos, recuperación ante excepciones de
  handler, limpieza de FSM, callbacks caducados/corruptos, monedas y mínimo
  de pago, incidencias completas (reintentar/reembolsar/ticket/abuso).
- **Invariantes de UI** (`tests/unit/test_ui_system.py`): `callback_data`
  ≤ 64 bytes, sin HTML en etiquetas, sin `:` en valores empaquetados,
  textos ≤ 4096 caracteres, salidas presentes.
- **Regresión estática de migraciones** (`tests/unit/test_migrations_static.py`):
  sin defaults enteros en columnas Boolean (familia BUG-001, PostgreSQL 16)
  y cadena `down_revision` lineal, sin necesidad de PostgreSQL.
- **Pruebas de arranque + health** (`tests/integration/test_boot_health.py`):
  arranque real (esquema + defaults idempotentes + conciliador) → `/health`
  `ok` con versión 1.1.0; y degradación honesta con componente caído.
- `/cancel` como salida universal de cualquier flujo con pasos.
- Estados de factura legibles en «Pagos y facturas» (mapa de estados).

### Sin cambios de compatibilidad
- **Sin migraciones nuevas** (el esquema 0001 de 1.0.x se mantiene: la
  actualización vía `scripts/update.sh` ejecuta `alembic upgrade head` como
  no-op seguro).
- `.env`, `config.local`, secretos y volúmenes intactos; `LIVE_ORDERS_ENABLED`
  y proveedores simulados por defecto sin tocar.
- Requisitos de memoria: el único estado nuevo en RAM es un set de IDs de
  usuarios en vuelo (despreciable) y el limitador ahora SE PURGA (menos RAM
  que 1.0.2 tras días de operación).

## [1.0.2] — 2026-11-30

Corrección urgente del arranque de Telegram (v1.0.1 instalada en la VPS InterServer:
API y PostgreSQL healthy, pero el bot no respondía a `/start` y no aparecía el log
«Bot en modo long polling»).

### Corregido
- **BUG-003 — Causa raíz exacta: `NameError: name 'logger' is not defined` en
  `run_bot()` (app/main.py:59)**. La función usaba `logger` en tres puntos
  (aviso sin token, log de webhook y log de long polling), pero `logger` solo
  existía como variable local de `main()`. Con `BOT_TOKEN` configurado la
  ejecución llegaba a `logger.info("Bot en modo long polling")` → NameError →
  la tarea "bot" moría. El fallo era **silencioso** porque `main()` lanzaba las
  tareas con `asyncio.create_task()` y jamás observaba su resultado: la
  referencia permanecía viva en la lista `tasks`, así que asyncio ni siquiera
  llegaba a emitir "Task exception was never retrieved". La API seguía
  respondiendo `/health` con `status=ok`.
  - `app/main.py`: `logger` ahora es modular; `run_bot()` separado en
    `build_bot()` (cableado verificable) + ciclo de vida; `get_me()` real con
    timeout de 15 s antes de prometer polling; cierre de sesión aiogram en
    `finally`.
  - `app/bot/handlers/__init__.py`: `build_routers()` ahora es re-entrante
    (desconecta routers antes de re-montar el árbol) — sin esto, cualquier
    reinicio del bot habría chocado con `RuntimeError: Router is already
    attached`.
  - **NUEVO** `app/services/supervisor.py` — `TaskSupervisor`: supervisión de
    tareas críticas. Registra toda excepción con traceback (redactando
    secretos), publica el estado por componente para `/health`, reintenta
    tareas resilientes (bot, reconciliador) con backoff exponencial
    1→2→4→8→15→30→60 s y, si muere una tarea crítica no reiniciable (api),
    activa la parada ordenada para que Docker reinicie el contenedor entero.
  - `app/services/scheduler.py`: el reconciliador publica estado `running`
    tras su primer ciclo OK.
- **BUG-004 — `/health` por componente**: antes solo verificaba `SELECT 1`.
  Ahora informa `components: {api, database, telegram, reconciler}` con estados
  `ok/disabled/starting/running/restarting/failed` + `*_last_error` redactado.
  Si Telegram está configurado pero caído, el estado global pasa a `degraded`
  (HTTP 200: reiniciar el contenedor no arregla el bot y rompería la API/IPN);
  solo un fallo de PostgreSQL responde 503 (Docker lo marca unhealthy).
  Nunca se reporta operativo lo que no se puede verificar (`unknown` = fallo).
- **BUG-005 — Falso fallo de actualización**: `scripts/update.sh` hacía un
  `sleep 5` con un único intento de health check (reportaba fallo mientras el
  contenedor seguía iniciándose). Ahora reintenta hasta 120 s a intervalos de
  5 s, distingue "iniciándose…" de "fallo definitivo", detecta temprano
  contenedores en bucle de reinicio, interpreta el `/health` por componente y
  sale con código diferenciado (0 = ok, 2 = servicio arriba pero degradado,
  1 = fallo definitivo con logs). No toca `.env`, claves ni volúmenes.
- `app/logging_setup.py`: la redacción de secretos además de los prefijos
  conocidos (`hpx_`, `github_pat_`, `x-access-token:`) cubre cualquier token de
  bot de Telegram por su forma `\d+:<secreto>`; nuevo helper `redact_text()`
  reutilizado por `/health` y por los errores de tareas.

### Añadido
- `app/services/container.py`: `component_state` (estado por componente),
  `bot` y `dp` como campos del contenedor.
- Pruebas nuevas (77 en total, todas verdes):
  - `tests/unit/test_supervisor.py` — excepciones de tareas simuladas:
    reintento con backoff, parada ante fallo crítico, estados, redacción.
  - `tests/unit/test_health_components.py` — health ante bot caído/reiniciando,
    reconciliador caído, DB caída (503), estados desconocidos y sin fuga de
    tokens en la respuesta.
  - `tests/unit/test_admin_access.py` — control de acceso administrativo
    (por ADMIN_IDS y por rol).
  - `tests/integration/test_bot_lifecycle.py` — inicialización de Telegram con
    **cliente simulado** (BaseSession propio con conversión idéntica a
    `check_response`), registro de routers y middlewares, `/start` con
    actualización simulada (responde menú y crea admin), modo webhook, bot
    deshabilitado y fallo de `get_me` supervisado con reintento.

### Validación
- Suite completa: 77 passed, 1 skipped (el de PG requiere `TEST_POSTGRES_URL`).
- **PostgreSQL 16 real** (binarios 16.19, TCP aislado): migraciones Alembic
  desde BD vacía + arranque de la app en `APP_ENV=production` + `/health` por
  componentes (`{"status":"ok","components":{"api":"ok","database":"ok",
  "telegram":"disabled","reconciler":"running"}}`, versión 1.0.2).
- Sin compras ni pagos reales: HProxy y NOWPayments en modo mock;
  `LIVE_ORDERS_ENABLED=false` intacto.

### Seguridad
- No se modifican secretos ni credenciales: `.env`, `config.local`, claves de
  cifrado y volumen PostgreSQL se conservan íntegros en la actualización.

## [1.0.1] — 2026-11-30

Corrección urgente de la primera instalación real (VPS InterServer, Ubuntu 26.04.1 LTS,
1 vCPU / 2 GB RAM, Docker 29.1.3, PostgreSQL 16 contenerizado).

### Corregido
- **BUG-001 — Migraciones incompatibles con PostgreSQL**: la migración 0001 generaba
  `cost_is_final_resale BOOLEAN DEFAULT 1`, `available DEFAULT 1`, `enabled DEFAULT 0`,
  `pricing_rules.enabled DEFAULT 1`, `payments.is_final DEFAULT 0` y
  `webhook_events.signature_valid DEFAULT 0`. PostgreSQL 16 rechaza un entero como default
  de una columna BOOLEAN (`DatatypeMismatchError 42804`); SQLite los aceptaba por tipado
  dinámico. Defaults corregidos a `sa.true()`/`sa.false()` en la migración y añadidos los
  mismos `server_default` en los modelos (paridad total entre Alembic y `create_all`).
  Además, `products.cost_is_final_resale` quedó alineado con el modelo (`false`).
  Validado sobre **PostgreSQL 16.16 real**: migración desde BD vacía, inspección de
  `information_schema` (0 defaults enteros), round-trip `downgrade`/`upgrade`, arranque de la
  app y health check (`{"status":"ok","version":"1.0.1"}`).
- **BUG-002 — Clave GPG del repositorio oficial de Docker**: el instalador (`umask 077`)
  dejaba `/etc/apt/keyrings/docker.gpg` con permisos 600 → `gpgv` de apt no podía leerla
  ("docker.gpg is not readable by user executing gpgv", "unsupported filetype",
  "NO_PUBKEY 7EA0A9C3F273FCD8"). Ahora se instala la clave oficial como `docker.asc` con
  `install -m 0644` (inmune al umask), se limpian restos de intentos previos y el repositorio
  se declara en formato deb822 (`Signed-By` explícito). La verificación criptográfica
  permanece SIEMPRE activa; el fallback a `docker.io` de Ubuntu se conserva.
- `scripts/install.sh`: el bloque de configuración local llamaba a `log()` antes de su
  definición (error 127) y los prompts opcionales exigían valor — reordenado y corregido.

### Añadido
- `config.local` (gitignored, permisos 600, plantilla `config.local.example`): preferencias
  no secretas reutilizables (`APP_ENV`, `ADMIN_IDS`, `SUPPORT_USERNAME`, `PUBLIC_BASE_URL`,
  `MARKUP_PERCENT`) para no volver a introducirlas en cada instalación/reconfiguración.
  Los secretos siguen viviendo solo en `.env`, que el instalador conserva y respalda.
- `scripts/validate-pg.sh` — validación de integración real contra PostgreSQL 16
  (modos `--docker` con `postgres:16-alpine` efímero y `--host`).
- `tests/integration/test_postgres_migrations.py` — guarda de regresión BUG-001: ejecuta
  Alembic sobre PostgreSQL real, verifica defaults booleanos en `information_schema`,
  server defaults en INSERT y round-trip. Se omite sin `TEST_POSTGRES_URL`.
- Marcador pytest `integration` registrado en `pyproject.toml`.

### Seguridad
- No se modifica la política de secretos: `.env` con 600, `config.local` con 600, ambos
  gitignored; el instalador fuerza `LIVE_ORDERS_ENABLED=false`; claves generadas
  automáticamente intactas; la verificación de firmas apt no se desactiva en ningún caso.

## [1.0.0] — 2026-11-30

Primera versión completa de HJ Proxy Store (proyecto independiente de BotUlp).

### Añadido
- Núcleo comercial: catálogo dinámico desde HProxy (`GET /products`), motor de precios con
  recargo global/categoría/producto, suelo de precio, beneficio mínimo, modo de absorción
  de comisiones y guardia anti doble recargo (`cost_is_final_resale`).
- Flujo comercial completo: cotización → aceptación de términos → pedido → factura
  NOWPayments → verificación oficial → aprovisionamiento → entrega → contabilidad.
- Integración NOWPayments: facturas, montos mínimos dinámicos, selección de criptos,
  IPN con firma HMAC-SHA512 oficial, verificación por API, deduplicación de webhooks,
  detección de pagos parciales/vencidos/reembolsados, conciliación periódica.
- Integración HProxy (API de reventa verificada): órdenes idempotentes, crédito del
  cliente final, planes y generación de líneas, IPs dedicadas, balance con alertas.
- Bot de Telegram (aiogram 3.x): menús de cliente y panel de administrador protegido por
  ID con dashboard, gestión de catálogo/precios/clientes/incidencias, mantenimiento,
  exportación CSV y auditoría.
- Base de datos normalizada (12 tablas) con migraciones Alembic y libro contable inmutable.
- Seguridad: variables de entorno, rate limiting, aislamiento por usuario, cifrado
  opcional en reposo (Fernet), auditoría de acciones, condiciones de uso y reportes de abuso.
- Despliegue: Dockerfile + docker-compose (PostgreSQL ajustado a VPS 1-2 GB), scripts de
  instalación/backup/restore/update, Nginx + logrotate de ejemplo, health checks.
- Pruebas: 50 pruebas unitarias y de integración con mocks de ambos proveedores (100% verdes).

### Seguridad
- Se entrega con `LIVE_ORDERS_ENABLED=false`: ninguna operación real sin activación explícita.
- `.env.example` sin credenciales; `.gitignore` excluye secretos y bases locales.

### Instalación (actualización 2026-11-30 — VPS InterServer Ubuntu 26.04.1 LTS)
- `scripts/install.sh` reescrito como **instalador interactivo seguro**: secretos ocultos con
  `read -rs`, validación de formatos (BOT_TOKEN, ADMIN_IDS, MARKUP_PERCENT, URLs), `.env` con
  `umask 077` + `chmod 600`, resumen final con secretos enmascarados y backup `.env.bak-*`
  antes de reconfigurar.
- Claves generadas automáticamente: `POSTGRES_PASSWORD`, `NOWPAYMENTS_PATH_TOKEN`,
  `DATA_ENCRYPTION_KEY` (Fernet) y `BOT_WEBHOOK_SECRET`.
- `LIVE_ORDERS_ENABLED=false` forzado (el instalador revierte `true` a `false`).
- Preflight de sistema: detección Ubuntu 24.04/26.04 LTS, RAM/disco, creación de swap 2 GB,
  instalación de Docker + Compose v2 (repo oficial con soporte 26.04 y fallback a `docker.io`).
- Modo `--gen-env-only` (reconfigurar sin Docker) y `--selftest` (prueba de validadores).
- docker-compose: límites de memoria (`app` 512 MB, `db` 768 MB), `pids_limit`, `nofile`,
  `maintenance_work_mem=32MB`; Dockerfile con `MALLOC_ARENA_MAX=2` para 1 vCPU / 2 GB RAM.
- `docs/instalacion.md` reescrita para VPS InterServer (Ubuntu 26.04.1 LTS): comandos en orden,
  revisión de seguridad del procedimiento, consumo de memoria esperado y pruebas con mocks.
- Corrección del instalador: los prompts ahora se emiten a `stderr` (antes contaminaban el valor
  capturado en la sustitución de comandos) y `rand_str` ya no muere por SIGPIPE.
