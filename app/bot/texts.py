"""Textos en español para el bot. Tono profesional y claro. HTML parse mode."""

from __future__ import annotations

from app.services.settings_service import TERMS_VERSION

WELCOME = (
    "<b>HJ Proxy Store</b> — tienda de proxies bajo demanda.\n\n"
    "Compra proxies residenciales, ISP, IPv4, IPv6 y datacenter con pago en "
    "criptomonedas. El catálogo y los precios provienen directamente del "
    "proveedor y se aplican en el momento de tu compra.\n\n"
    "Usa el menú para empezar. Antes de tu primera compra debes aceptar las "
    "condiciones de uso."
)

MENU_TITLE = "¿Qué quieres hacer?"

TERMS_TEXT = (
    "<b>Condiciones de uso</b> (versión {version})\n\n"
    "1. <b>Uso legítimo</b>: el servicio está destinado exclusivamente a usos "
    "legítimos y autorizados (p. ej. análisis de datos públicos, verificación de "
    "anuncios, pruebas de aplicaciones).\n"
    "2. <b>Prohibiciones</b>: intrusiones o intentos de acceso no autorizado, "
    "robo o suplantación de credenciales, fraude, spam, distribución de malware, "
    "evasión de controles de seguridad, actividad ilegal según tu jurisdicción.\n"
    "3. <b>Responsabilidad</b>: eres el único responsable del uso que des a los "
    "proxies adquiridos. El incumplimiento provoca suspensión de la cuenta sin "
    "derecho a reembolso de consumos.\n"
    "4. <b>Pagos</b>: los pagos se procesan en criptomonedas vía NOWPayments. "
    "Un pedido solo se procesa tras la verificación del pago mediante mecanismos "
    "oficiales; capturas de pantalla no son confirmaciones válidas.\n"
    "5. <b>Precios y disponibilidad</b>: precios y disponibilidad provienen del "
    "proveedor y pueden variar; la cotización de tu pedido queda fijada al "
    "aceptar estas condiciones.\n"
    "6. <b>Reembolsos</b>: solicitudes por errores de aprovisionamiento "
    "imputables a la tienda se tramitan por soporte. No hay reembolso por GB "
    "consumido.\n"
    "7. <b>Reporte de abuso</b>: canal disponible vía soporte. Los casos "
    "sospechosos pasan a revisión.\n\n"
    "Al aceptar, confirmas haber leído y aceptado esta versión vigente."
)

GUIDE_TEXT = (
    "<b>Guía de uso</b>\n\n"
    "1. <b>Comprar</b>: entra en «Comprar proxies», elige categoría y producto, "
    "la cantidad permitida (se respetan mínimos y máximos del proveedor) y "
    "revisa el resumen con el precio final.\n"
    "2. <b>Pagar</b>: acepta las condiciones, se genera una factura en "
    "criptomoneda. Paga desde la wallet antes de que venza.\n"
    "3. <b>Verificación</b>: el sistema verifica tu pago directamente con "
    "NOWPayments (webhook firmado + consulta oficial). No necesitas enviar "
    "comprobantes.\n"
    "4. <b>Entrega</b>: al confirmarse el pago, tu pedido se aprovisiona y "
    "aparece en «Mis productos». Los productos por GB te permiten generar "
    "líneas de proxy por país; las IP dedicadas se entregan con credenciales.\n"
    "5. <b>Soporte</b>: usa «Soporte» para cualquier incidencia; queda "
    "registrada con número de ticket.\n\n"
    "Consejos: guarda tus líneas con seguridad. Nadie de la tienda te pedirá "
    "tus credenciales por mensaje."
)

SUPPORT_INTRO = (
    "Describe tu consulta en un mensaje. Se creará un ticket con número para su "
    "seguimiento.\n\nEnvía <b>asunto</b> primero."
)

SUSPENDED_TEXT = (
    "⛔ Tu cuenta está suspendida y no puede realizar compras.\n\nMotivo: {reason}\n\n"
    "Si crees que es un error, contacta a soporte."
)

ERROR_GENERIC = "⚠️ Ocurrió un error procesando la solicitud. El equipo ya quedó notificado. Intenta más tarde."

NOT_AVAILABLE = "Este producto no está disponible en este momento."

LIVE_DISABLED_NOTE = (
    "ℹ️ Modo pre-activación: los pagos se registran correctamente pero el "
    "aprovisionamiento real está deshabilitado hasta que la tienda active la "
    "operación comercial."
)
