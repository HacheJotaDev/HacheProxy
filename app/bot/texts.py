"""Textos del bot (español, HTML de Telegram). Sistema de diseño HacheProxy v1.7.

Convenciones visuales (idénticas en Android, iOS y Telegram Desktop):
- Encabezado de pantalla: "<b>{emoji} {Título}</b>" + línea en blanco.
- Datos en líneas con viñeta "·"; bloques separados por línea en blanco.
- Sin caracteres decorativos de dibujo (━━, ▔, …): las líneas en blanco
  separan; los pies de marca usan un guion largo simple.
- Emojis: solo uno por encabezado y en botones de navegación principal.
- v1.7.0: los emojis del texto se envían como EMOJIS PREMIUM de Telegram
  (entidades tg-emoji con su ID del catálogo de app/bot/emojis.py): safe_edit
  y los envíos de arranque pasan el texto por pe(). En botones la etiqueta
  sigue siendo texto plano (Telegram no renderiza entidades ahí).
- Pie de marca (cursiva) únicamente en pantallas de nivel superior.

v1.6.3 — estilo «caja»: pantallas tarjeta con marco ╭───✦ … ╰───✦ y
bloques separados por «┈» (pedido del propietario); el saludo es personal.
v1.6.2 — rediseño limpio: sin pantalla de condiciones (el pedido conserva
su sello interno de versión), sin pantalla de soporte (solo un botón
«✉️ Contacto» directo cuando hay contacto configurado) y sin tecnicismos
(«incidente») en los mensajes del cliente.
"""

from __future__ import annotations

BRAND = "HacheProxy"

# ------------------------------------------------------------------ arranque

# v1.6.3: bienvenida con el estilo «caja» pedido: saludo personal,
# ventajas en tarjeta y CTA única. El pie «⭐️ Contacto» lo añade start.py
# solo cuando hay contacto oficial configurado.
WELCOME = (
    "{greeting}\n\n"
    "╭───✦ 🌐 HacheProxy\n"
    "├─ ⚡ Proxies premium de alto rendimiento\n"
    "├─ 💳 Pago en criptomonedas\n"
    "├─ 🚀 Entrega automática en minutos\n"
    "╰───✦\n\n"
    "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n\n"
    "Elige tu plan y recibe tus proxies aquí mismo 👇"
)

MENU_TITLE = "<b>Menú principal</b>\n\n¿Qué quieres hacer?"

# v1.3.0: MOCK_PROVIDER_NOTE se eliminó del entorno comercial — el arranque ya
# se niega sin integraciones reales, así que el menú no menciona simuladores.

# v1.3.1: con el gate comercial apagado no se aceptan pagos reales (antes el
# aviso prometía que «el pago queda registrado» — ya no se cobra nada).
LIVE_DISABLED_NOTE = (
    "ℹ️ <i>Pre-activación: la tienda aún no acepta pagos; las compras están "
    "deshabilitadas hasta la apertura comercial.</i>"
)

# v1.4.0 (BUG-01): etiqueta de coste sin verificar — jamás se muestra $0.00.
PRICE_PENDING = "Precio pendiente de verificar"

STORE_PREACTIVATION = (
    "🛠 <b>Pre-activación</b>\n\n"
    "La tienda todavía no acepta pagos: no se ha creado ningún pedido ni se ha "
    "cobrado nada.\n\nPodrás completar tu compra cuando abramos oficialmente."
)

# v1.8.4 (marca blanca): el bot se presenta como VENDEDOR OFICIAL — el
# cliente jamás percibe que hay un upstream: nada de «proveedor», «pasarela»,
# marcas de terceros ni avisos a terceros. Toda causa real vive en el panel
# del administrador; al cliente solo llegan explicaciones de tienda oficial.
PROVIDER_UNAVAILABLE = (
    "⚠️ <b>No hemos podido procesar tu pago ahora mismo.</b>\n\n"
    "Tu pedido quedó cancelado y no se ha cobrado nada. "
    "Inténtalo de nuevo en unos minutos; si continúa, escríbenos al contacto."
)

# ------------------------------------------------------------------ contacto

# v1.6.2: SIN pantalla de soporte dentro del bot. Si hay contacto oficial
# (SUPPORT_USERNAME), el menú principal lleva un botón «✉️ Contacto» que
# abre directamente el chat de Telegram; sin contacto, no aparece.
CONTACT_LABEL = "✉️ Contacto"

# ------------------------------------------------------------------ factura

# v1.5.0: nota de la factura (estilo BotUlp): una sola línea, sin tecnicismos.
FACTURA_NOTE = "El pago será verificado antes de procesar tu pedido."

# ------------------------------------------------------------------ errores

# v1.6.2: corto y profesional, sin tecnicismos («incidente») para el cliente.
ERROR_GENERIC = "⚠️ Algo salió mal. Inténtalo de nuevo en unos minutos."

# v1.8.4 (marca blanca): la causa exacta vive en el panel del administrador;
# el cliente recibe la explicación natural de una tienda oficial.
PAYMENT_REQUEST_INVALID = (
    "🚫 <b>No hemos podido iniciar tu pago.</b>\n\n"
    "Tu pedido quedó cancelado y no se ha cobrado nada. "
    "Inténtalo de nuevo en unos minutos; si continúa, escríbenos al contacto."
)

# v1.1.1 → v1.8.4 (marca blanca): al cliente se le explica QUÉ pasó y en qué
# estado queda su pedido con lenguaje de tienda oficial («el pago», nunca
# «pasarela», «proveedor» ni marcas de terceros); el diagnóstico completo va
# al panel del administrador.
PAYMENT_GATEWAY_UNAVAILABLE = (
    "⚠️ <b>El pago no está disponible en este momento.</b>\n\n"
    "Tu pedido quedó <b>cancelado</b> y no se ha cobrado nada. Puedes repetir "
    "la compra en unos minutos: se generará una cotización nueva."
)

ERROR_RATE_LIMIT = "⏳ Demasiadas solicitudes seguidas. Espera unos segundos."

ERROR_BUSY = "⏳ Espera a que termine la operación anterior."

NOT_AVAILABLE = "Este producto ya no está disponible en este momento."

SELECTION_EXPIRED = (
    "La selección expiró (la sesión de compra se reinicia tras un rato o tras "
    "otra compra). Vuelve a empezar desde «Comprar proxies»."
)

SUSPENDED_TEXT = (
    "<b>⛔ Cuenta suspendida</b>\n\n"
    "Motivo: {reason}\n\n"
    "No puedes realizar compras en este estado. Si crees que se trata de un "
    "error, escríbenos."
)
