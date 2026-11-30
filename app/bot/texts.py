"""Textos del bot (español, HTML de Telegram). Sistema de diseño HacheProxy v1.1.

Convenciones visuales (idénticas en Android, iOS y Telegram Desktop):
- Encabezado de pantalla: "<b>{emoji} {Título}</b>" + línea en blanco.
- Datos en líneas con viñeta "·"; bloques separados por línea en blanco.
- Sin caracteres decorativos de dibujo (━━, ▔, …): las líneas en blanco
  separan; los pies de marca usan un guion largo simple.
- Emojis: solo uno por encabezado y en botones de navegación principal.
- Pie de marca (cursiva) únicamente en pantallas de nivel superior.
- Los textos de funciones simuladas se identifican SIEMPRE como tales.
"""

from __future__ import annotations

BRAND = "HacheProxy"

# ------------------------------------------------------------------ arranque

WELCOME = (
    "<b>🌐 {brand}</b>\n"
    "<i>Proxies bajo demanda, con entrega directa en Telegram.</i>\n\n"
    "Compra proxies residenciales, ISP, IPv4 e IPv6 con pago en criptomonedas. "
    "Eliges el producto, aceptas la cotización y recibes la entrega en este chat. "
    "Los precios provienen del proveedor y quedan fijados en el momento de tu compra.\n\n"
    "Empieza con <b>🛒 Comprar proxies</b>. Para tu primera compra deberás aceptar "
    "las condiciones de uso."
).format(brand=BRAND)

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

# v1.4.0 (BUG-04): sin monedas de pago disponibles (causa en Mantenimiento).
NO_COINS_TEXT = (
    "⛔ Temporalmente no hay criptomonedas de pago disponibles.\n\n"
    "No se ha creado ningún pedido ni se ha cobrado nada. "
    "Inténtalo de nuevo más tarde o escríbenos por soporte."
)

STORE_PREACTIVATION = (
    "🛠 <b>Pre-activación</b>\n\n"
    "La tienda todavía no acepta pagos: no se ha creado ningún pedido ni se ha "
    "cobrado nada.\n\nPodrás completar tu compra cuando abramos oficialmente."
)

PROVIDER_UNAVAILABLE = (
    "⚠️ <b>No hemos podido procesar tu pago ahora mismo.</b>\n\n"
    "Tu pedido quedó cancelado y no se ha cobrado nada. "
    "Inténtalo de nuevo en unos minutos."
)

# ------------------------------------------------------------------ contenido

TERMS_TEXT = (
    "<b>📜 Condiciones de uso</b> — versión {version}\n\n"
    "<b>1 · Uso legítimo</b>\n"
    "El servicio se destina exclusivamente a usos legítimos y autorizados "
    "(análisis de datos públicos, verificación de anuncios, pruebas de aplicaciones).\n\n"
    "<b>2 · Prohibiciones</b>\n"
    "Intrusiones o accesos no autorizados, robo o suplantación de credenciales, "
    "fraude, spam, distribución de malware, evasión de controles de seguridad y "
    "cualquier actividad ilegal en tu jurisdicción.\n\n"
    "<b>3 · Responsabilidad</b>\n"
    "Eres el único responsable del uso que des a los proxies adquiridos. El "
    "incumplimiento provoca la suspensión de la cuenta sin derecho a reembolso "
    "de los consumos.\n\n"
    "<b>4 · Pagos</b>\n"
    "Los pagos se procesan en criptomonedas vía NOWPayments. Un pedido solo se "
    "procesa tras la verificación del pago mediante mecanismos oficiales; una "
    "captura de pantalla no es confirmación válida.\n\n"
    "<b>5 · Precios y disponibilidad</b>\n"
    "Precios y disponibilidad provienen del proveedor y pueden variar; la "
    "cotización de tu pedido queda fijada al aceptar estas condiciones.\n\n"
    "<b>6 · Reembolsos</b>\n"
    "Las solicitudes por errores de aprovisionamiento imputables a la tienda se "
    "tramitan por soporte. No hay reembolso por GB consumido.\n\n"
    "<b>7 · Reporte de abuso</b>\n"
    "Canal disponible a través de soporte. Los casos sospechosos pasan a revisión."
)

GUIDE_TEXT = (
    "<b>📖 Guía de uso</b>\n\n"
    "<b>1 · Comprar</b>\n"
    "Entra en «Comprar proxies», elige categoría y producto, y ajusta la cantidad "
    "dentro de los límites del proveedor. Revisa el resumen con el precio final.\n\n"
    "<b>2 · Pagar</b>\n"
    "Acepta las condiciones y se generará una factura en criptomoneda. Paga desde "
    "tu wallet antes de que venza.\n\n"
    "<b>3 · Verificación</b>\n"
    "El sistema verifica el pago directamente con NOWPayments (webhook firmado y "
    "consulta oficial). No necesitas enviar comprobantes.\n\n"
    "<b>4 · Entrega</b>\n"
    "Confirmado el pago, el pedido se aprovisiona y aparece en «Mis productos». "
    "Los productos por GB permiten generar líneas de proxy por país; las IP "
    "dedicadas se entregan con sus credenciales.\n\n"
    "<b>5 · Soporte</b>\n"
    "Cualquier incidencia se tramita desde «Soporte» y queda registrada con "
    "número de ticket.\n\n"
    "Guarda tus líneas con seguridad: nadie de la tienda te pedirá jamás tus "
    "credenciales por mensaje."
)

# ------------------------------------------------------------------ soporte

SUPPORT_MENU = (
    "<b>🛟 Soporte</b>\n\n"
    "Abre un ticket describiendo tu consulta: quedará registrado con número de "
    "seguimiento y te responderemos en este mismo chat.\n\n"
    "Si prefieres contacto directo, también puedes escribir al soporte."
)

SUPPORT_TICKET_CTA = "✉️ Abrir un ticket"

SUPPORT_ASK_SUBJECT = (
    "<b>✉️ Nuevo ticket · paso 1 de 2</b>\n\n"
    "Escribe el <b>asunto</b> de tu consulta en un mensaje (una línea)."
)

SUPPORT_ASK_MESSAGE = (
    "<b>✉️ Nuevo ticket · paso 2 de 2</b>\n\n"
    "Ahora describe tu consulta con detalle. Se enviará con el asunto guardado."
)

SUPPORT_TICKET_CREATED = (
    "✅ Ticket <b>#{ticket_id}</b> creado.\n\n"
    "Guardar el número te permitirá hacer seguimiento. Te responderemos por aquí."
)

# ------------------------------------------------------------------ errores

ERROR_GENERIC = (
    "⚠️ Ocurrió un error inesperado al procesar la solicitud. El incidente quedó "
    "registrado y el equipo fue notificado. Inténtalo de nuevo en unos minutos."
)

# v1.1.1: la pasarela rechazó la factura (p. ej. HTTP 403 por credenciales o
# entorno). Al cliente se le explica QUÉ pasó y en qué estado queda su pedido,
# sin detalles técnicos ni credenciales; el diagnóstico completo va al admin.
PAYMENT_GATEWAY_UNAVAILABLE = (
    "⚠️ La pasarela de pagos no está disponible en este momento.\n\n"
    "Tu pedido quedó <b>cancelado</b> y no se ha cobrado nada. Ya puedes "
    "repetir la compra: se generará una cotización nueva."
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
    "error, contacta con soporte."
)
