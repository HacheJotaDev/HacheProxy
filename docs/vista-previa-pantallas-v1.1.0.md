# Vista previa de las pantallas — HacheProxy v1.1.0

Generadas recorriendo el bot real con el cliente simulado de pruebas
(`tests/integration/tg_client.py`) sobre el catálogo mock: el texto y los
botones son exactamente los que produce el código en ejecución.

### Bienvenida (/start)

```html
<b>🌐 HacheProxy</b>
<i>Proxies bajo demanda, con entrega directa en Telegram.</i>

Compra proxies residenciales, ISP, IPv4 e IPv6 con pago en criptomonedas. Eliges el producto, aceptas la cotización y recibes la entrega en este chat. Los precios provienen del proveedor y quedan fijados en el momento de tu compra.

Empieza con <b>🛒 Comprar proxies</b>. Para tu primera compra deberás aceptar las condiciones de uso.

⚠️ <i>Modo demostración: el catálogo procede de un proveedor simulado y las facturas no mueven dinero real.</i>
```
**Botones:**

```
[🛒 Comprar proxies] · [📦 Mis productos]
[💳 Pagos y facturas] · [🧾 Historial de pedidos]
[👤 Mi cuenta] · [🛟 Soporte]
[📖 Guía de uso] · [📜 Términos]
```

### Comprar proxies — categorías

```html
<b>🛒 Comprar proxies</b>

Elige una categoría:
```
**Botones:**

```
[Residencial]
[ISP]
[‹‹ Menú principal]
```

### Productos de la categoría

```html
<b>Productos disponibles</b>

Elige un producto:
```
**Botones:**

```
[Residencial Lite (demo)]
[‹ Categorías] · [‹‹ Menú principal]
```

### Ficha de producto (per-GB)

```html
<b>📦 Residencial Lite (demo)</b>
<i>Proxies residenciales rotativos por GB — PRODUCTO DEMO del modo mock</i>
· Unidad: GB
· Cantidad mínima: 1 GB
· Cantidad máxima: 500 GB
· El precio final se calcula en el momento de la cotización.

⚠️ <i>Producto de catálogo simulado (modo demostración).</i>
```
**Botones:**

```
[🔢 Elegir cantidad]
[‹ Categorías] · [‹‹ Menú principal]
```

### Selector de cantidad

```html
<b>🔢 Cantidad</b>

Producto: <b>Residencial Lite (demo)</b>
Escribe un número o usa los botones.
```
**Botones:**

```
[−] · [2 GB] · [+]
[Mínimo 1] · [Máximo 500]
[✓ Cotizar y continuar]
[✕ Cancelar compra] · [‹‹ Menú principal]
```

### Resumen del pedido (cotización)

```html
<b>🧾 Resumen del pedido</b>

Producto: <b>Residencial Lite (demo)</b>
Cantidad: <b>2 GB</b>

Precio total: <b>$0.80</b> USD
≈ $0.40 por GB

<b>Detalle</b>
· Recargo aplicado: 100% sobre el costo del proveedor
· Comisión estimada de la pasarela: $0.00

Condiciones: versión 1.0-20261130. Al continuar aceptas las condiciones de uso y el uso legítimo del servicio.
```
**Botones:**

```
[✓ Acepto y continúo]
[✕ Cancelar compra]
```

### Selección de criptomoneda

```html
<b>💱 Criptomoneda de pago</b>

Elige con qué moneda pagarás. También puedes dejar que se determine al abrir la factura.
```
**Botones:**

```
[BTC] · [ETH]
[💱 Elegir moneda al pagar]
[✕ Cancelar compra] · [‹‹ Menú principal]
```

### Factura generada

```html
⏳ Esperando pago

<b>Pedido HJ-20261130-0719</b>
· Producto: residential-lite
· Cantidad: 2 GB
· Total: $0.80

<b>💳 Factura generada</b>
· Importe: <b>$0.80</b>

<a href="https://mock.nowpayments.demo/payment/?iid=mock_inv_29e61a86afbf">➡️ Abrir página de pago</a>

El pago se verifica automáticamente con NOWPayments (webhook firmado y consulta oficial). No envíes capturas de pantalla: no son confirmación.
```
**Botones:**

```
[➡️ Abrir página de pago → https://mock.nowpayments.demo/payment/?iid=mock_inv_29e61a86afbf] · [🔄 Verificar pago]
[✕ Cancelar pedido]
[‹‹ Menú principal]
```

### Mis productos (con pedido completado)

```html
<b>📦 Mis productos</b>

Selecciona un pedido para ver su entrega:
```
**Botones:**

```
[📦 HJ-20261130-CADB]
[🧾 Historial] · [‹‹ Menú principal]
```

### Entrega del pedido

```html
<b>📦 Entrega del pedido HJ-20261130-CADB</b>

Plan activo · 5 GB
· Plan: <code>pln_544e1bce4ab5</code>
· Genera tus líneas de proxy desde «Mis productos».
```
**Botones:**

```
[🔑 Generar líneas de proxy]
[📦 Mis productos] · [‹‹ Menú principal]
```

### Pagos y facturas

```html
<b>💳 Últimas facturas</b>

· …e61a86afbf — $0.80 — ⏳ Esperando pago
· …ad8c572008 — $2.00 — ✅ Completado

<i>La verificación consulta la API oficial de NOWPayments.</i>
```
**Botones:**

```
[🔄 Verificar …e61a86afbf]
[🔄 Verificar …ad8c572008]
[‹‹ Menú principal]
```

### Historial de pedidos

```html
<b>🧾 Historial de pedidos</b>

· ⏳ pago HJ-20261130-0719 — $0.80
· ✅ HJ-20261130-CADB — $2.00
```
**Botones:**

```
[Ver estado · HJ-20261130-0719]
[Ver estado · HJ-20261130-CADB]
[📦 Mis productos]
[‹‹ Menú principal]
```

### Mi cuenta

```html
<b>👤 Mi cuenta</b>

· ID de Telegram: <code>777</code>
· Usuario: @user777
· Estado: <b>✅ activa</b>

<b>Actividad</b>
· Pedidos: 2 (1 completados)
· Total gastado: $2.00

<b>Condiciones</b>
· Versión aceptada: 1.0-20261130
· Miembro desde: 2026-11-30
```
**Botones:**

```
[📦 Mis productos] · [🧾 Historial]
[‹‹ Menú principal]
```

### Soporte (con contacto directo)

```html
<b>🛟 Soporte</b>

Abre un ticket describiendo tu consulta: quedará registrado con número de seguimiento y te responderemos en este mismo chat.

Si prefieres contacto directo, también puedes escribir al soporte.
```
**Botones:**

```
[✉️ Abrir un ticket]
[💬 Contactar soporte → https://t.me/soporte_demo]
[‹‹ Menú principal]
```

### Nuevo ticket — paso 1

```html
<b>✉️ Nuevo ticket · paso 1 de 2</b>

Escribe el <b>asunto</b> de tu consulta en un mensaje (una línea).
```
**Botones:**

```
[✕ Cancelar] · [‹‹ Menú principal]
```

### Guía de uso

```html
<b>📖 Guía de uso</b>

<b>1 · Comprar</b>
Entra en «Comprar proxies», elige categoría y producto, y ajusta la cantidad dentro de los límites del proveedor. Revisa el resumen con el precio final.

<b>2 · Pagar</b>
Acepta las condiciones y se generará una factura en criptomoneda. Paga desde tu wallet antes de que venza.

<b>3 · Verificación</b>
El sistema verifica el pago directamente con NOWPayments (webhook firmado y consulta oficial). No necesitas enviar comprobantes.

<b>4 · Entrega</b>
Confirmado el pago, el pedido se aprovisiona y aparece en «Mis productos». Los productos por GB permiten generar líneas de proxy por país; las IP dedicadas se entregan con sus credenciales.

<b>5 · Soporte</b>
Cualquier incidencia se tramita desde «Soporte» y queda registrada con número de ticket.

Guarda tus líneas con seguridad: nadie de la tienda te pedirá jamás tus credenciales por mensaje.
```
**Botones:**

```
[‹‹ Menú principal]
```

### Términos y condiciones (extracto)

```html
<b>📜 Condiciones de uso</b> — versión 1.0-20261130

<b>1 · Uso legítimo</b>
El servicio se destina exclusivamente a usos legítimos y autorizados (análisis de datos públicos, verificación de anuncios, pruebas de aplicaciones).

<b>2 · Prohibiciones</b>
Intrusiones o accesos no autorizados, robo o suplantación de credenciales, fraude, spam, distribución de malware, evasión de controles de seguridad y cualquier actividad ilegal en tu jurisdicción.

<b>3 · Responsabilidad</b>
Eres el único responsable del uso que des a los proxies adquiridos. El incumplimiento provoca la suspensión de la cuenta sin derecho a reembolso de los consumos.

<b>4 · Pagos</b>
Los pagos se procesan en criptomonedas vía NOWPayments. Un pedido solo se procesa tras la verificación del pago mediante mecanismos oficiales; una captura de pantalla no es confirmación válida.

<b>5 · Precios y disponibilidad</b>
Precios y disponibilidad provienen del proveedor y pueden variar; la cotización de tu pedido queda fijada al aceptar estas condiciones.

<b>6 · Reembolsos</b>
Las solicitudes por errores de aprovisionamiento imputables a la tienda se tramitan por soporte. No hay reembolso por GB consumido.

<b>7 · Reporte de abuso</b>
Canal disponible a través de soporte. Los casos sospechosos pasan a revisión.
```
**Botones:**

```
[‹‹ Menú principal]
```

### Cuenta suspendida (bloqueo de compra)

```html
<b>⛔ Cuenta suspendida</b>

Motivo: revisión de uso (demostración)

No puedes realizar compras en este estado. Si crees que se trata de un error, contacta con soporte.
```
**Botones:**

```
[‹‹ Menú principal]
```

### Panel de administración (entrada /admin)

```html
<b>🛠 Panel de administración</b>

Operación: <b>Dashboard</b> · <b>Incidencias</b>
Comercio: <b>Precios</b> · <b>Catálogo</b>
Clientes y sistema: <b>Clientes</b> · <b>Mantenimiento</b> · <b>Exportar</b> · <b>Auditoría</b>
```
**Botones:**

```
[📊 Dashboard] · [🚨 Incidencias]
[🧮 Precios] · [🗂 Catálogo]
[👥 Clientes]
[🔧 Mantenimiento] · [📤 Exportar]
[📝 Auditoría]
[‹‹ Menú de cliente]
```

### Dashboard

```html
<b>📊 Dashboard</b>

<b>Hoy</b>
· Ingresos $2.00 · Bruto $0.99 · Neto $0.99

<b>Últimos 7 días</b>
· Ingresos $2.00 · Bruto $0.99 · Neto $0.99

<b>Últimos 30 días</b>
· Ingresos $2.00 · Bruto $0.99 · Neto $0.99

<b>Pedidos por estado</b>
awaiting_payment: 1 · completed: 1

<b>Proveedor</b>
· Saldo: — (umbral $10.00)
· Aprovisionamiento real: <b>✅ habilitado</b>

<b>Pendiente de gestión</b>
· Tickets abiertos: 1
· Reportes de abuso: 1

<b>Sistema</b>
· Modo proveedor: mock · NOWPayments sandbox: sí
```
**Botones:**

```
[📊 Dashboard] · [🚨 Incidencias]
[🧮 Precios] · [🗂 Catálogo]
[👥 Clientes]
[🔧 Mantenimiento] · [📤 Exportar]
[📝 Auditoría]
[‹‹ Menú de cliente]
```

### Incidencias

```html
<b>🚨 Incidencias</b>

<b>Pedidos en revisión</b> · 0
<b>Tickets abiertos</b> · 1
<b>Reportes de abuso</b> · 1
```
**Botones:**

```
[Ticket #1 · No puedo generar líneas]
[Reporte #1 (spam)]
[‹ Panel]
```

### Precios y recargos

```html
<b>🧮 Precios y recargos</b>

· Recargo global: <b>100%</b>
· Comisión estimada: <b>0.50%</b>
· Comisiones incluidas en el precio: <b>no</b>
· Beneficio mínimo aceptable: <b>$0.00</b>
· Suelo de precio: <b>$0.00</b>

<b>Reglas adicionales</b>
· Sin reglas adicionales.
```
**Botones:**

```
[✏️ Recargo global] · [✏️ Comisión %]
[✏️ Beneficio mínimo] · [✏️ Suelo de precio]
[🔁 Incluir comisiones: no → sí]
[📂 Regla por categoría]
[‹ Panel]
```

### Catálogo (primeros productos)

```html
<b>🗂 Catálogo</b> (primeros 12)

✅ <b>#1</b> Residencial Lite (demo)
    residential · costo $0.20/GB
❌ <b>#2</b> Residencial Premium (demo)
    residential · costo $0.75/GB
❌ <b>#3</b> IPv4 por GB (demo)
    ipv4 · costo $0.23/GB
❌ <b>#4</b> IPv6 por GB (demo)
    ipv6 · costo $0.06/GB
❌ <b>#5</b> ISP Rotativo por GB (demo)
    isp · costo $0.32/GB
✅ <b>#6</b> ISP dedicado por IP (demo)
    isp · costo $2.50/IP

<i>El recargo se aplica sobre el costo; «quitar» hereda del global.</i>
```
**Botones:**

```
[⏸ Deshabilitar] · [🧮 Recargo]
[▶ Habilitar] · [🧮 Recargo]
[▶ Habilitar] · [🧮 Recargo]
[▶ Habilitar] · [🧮 Recargo]
[▶ Habilitar] · [🧮 Recargo]
[⏸ Deshabilitar] · [🧮 Recargo]
[🔄 Sincronizar con HProxy]
[‹ Panel]
```

### Clientes

```html
<b>👥 Últimos clientes</b>

🛠 <code>999</code> @user999
👤 <code>778</code> @u778
👤 <code>777</code> @user777
```
**Botones:**

```
[Ver 999]
[Ver 778]
[Ver 777]
[‹ Panel]
```

### Ficha de cliente

```html
<b>👤 Cliente</b>

· Telegram: <code>777</code> @user777
· Estado: <b>✅ activo</b>
· Motivo suspensión: —
· Pedidos: 2 (1 completados)
· Total gastado: $2.00
```
**Botones:**

```
[⛔ Suspender]
[‹ Clientes]
```

### Mantenimiento

```html
<b>🔧 Mantenimiento</b>

<b>Comercio</b>
· Aprovisionamiento real (LIVE_ORDERS): <b>✅ ON</b>

<b>Proveedor</b>
· Balance: —
· Umbral de alerta: $10.00
· Modo proveedor: mock

<b>Pasarela</b>
· NOWPayments sandbox: <b>sí</b>
· Tolerancia de precio: 0%
```
**Botones:**

```
[🔁 Aprovisionamiento: ON → OFF]
[🔄 Sincronizar catálogo]
[💵 Balance manual] · [🔔 Umbral saldo]
[‹ Panel]
```

### Exportar informes

```html
<b>📤 Exportar informes (CSV)</b>
```
**Botones:**

```
[📄 Pedidos 7 días] · [📄 Pedidos 30 días]
[📄 Libro contable 30d] · [📄 Pagos 30d]
[‹ Panel]
```

### Auditoría

```html
<b>📝 Auditoría · últimas acciones</b>

· <code>11-30 17:18</code> client:999 user.created user 3
· <code>11-30 17:18</code> admin:999 user.unsuspended user 1
· <code>11-30 17:18</code> admin:999 user.suspended user 1
· <code>11-30 17:18</code> system:- payment.invoice_created order 2
· <code>11-30 17:18</code> client:777 order.created order 2
· <code>11-30 17:18</code> system:- abuse.reported abuse_report 1
· <code>11-30 17:18</code> client:778 ticket.created ticket 1
· <code>11-30 17:18</code> client:778 user.created user 2
· <code>11-30 17:18</code> system:- order.completed order 1
· <code>11-30 17:18</code> system:- order.provisioning_started order 1
· <code>11-30 17:18</code> system:- order.paid order 1
· <code>11-30 17:18</code> system:- payment.invoice_created order 1
· <code>11-30 17:18</code> client:777 order.created order 1
· <code>11-30 17:18</code> client:777 user.created user 1
· <code>11-30 17:18</code> system:- catalog.synced catalog 
```
**Botones:**

```
[‹ Panel]
```
