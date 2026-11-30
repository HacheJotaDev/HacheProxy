# Política de seguridad — HJ Proxy Store

## Reporte de vulnerabilidades

Reporta vulnerabilidades en privado al propietario del repositorio (no abras issues
públicas con detalles técnicos de explotación). Se agradecen: descripción, pasos de
reproducción e impacto. Respuesta objetivo: 72 horas para triage.

## Modelo de amenazas y controles implementados

| Riesgo | Control |
| --- | --- |
| Secretos filtrados en el repo | `.env` nunca se publica (`\.gitignore`); `.env.example` sin valores; filtro de logs que oculta prefijos de claves (`hpx_`, tokens). |
| Webhook IPN falsificado | Firma HMAC-SHA512 oficial (cuerpo ordenado y serializado) verificada en tiempo constante; sin `NOWPAYMENTS_IPN_SECRET` el endpoint responde 503 y no acepta nada. |
| Bots que escanean el endpoint | Token aleatorio opcional en la ruta (`NOWPAYMENTS_IPN_PATH_TOKEN`). |
| Replays / callbacks duplicados | Deduplicación por hash del cuerpo en `webhook_events` (índice único). |
| Confirmación de pago falsa (capturas, botón "Ya pagué") | Jamás se aceptan: el estado y el importe se verifican contra la API oficial de NOWPayments antes de aprovisionar. |
| Pagos parciales | Se recibió menos de lo esperado → pedido a revisión humana; nunca se entrega. |
| Doble cobro por reintento | `Idempotency-Key` estable por pedido ante HProxy; transiciones atómicas de estado; el crédito al cliente es idempotente por `request_id`. |
| Abuso de compras simultáneas | Límites por usuario (pedidos abiertos, monto por operación, límite diario), rate limiting por usuario en Telegram. |
| Acceso entre clientes | Todas las consultas de pedidos/pagos filtran por `user_id`; el aislamiento en el proveedor es estructural (`X-Reseller-Customer-Id`). |
| Panel admin | Autorización por ID de Telegram (`ADMIN_IDS` + rol en DB); cada acción queda en `audit_logs`. |
| Credenciales de proxies en reposo | Cifrado opcional con Fernet (`DATA_ENCRYPTION_KEY`); sin clave se guardan en claro y se advierte en el arranque. |
| SQL injection | SQLAlchemy con parámetros enlazados; sin SQL construido por concatenación. |
| Entrada de usuario | Validación y longitud máxima en FSM; escape HTML en todos los textos que incluyen datos del usuario. |
| Clave API en navegador | El modelo de HProxy es server-to-server; ninguna clave llega al cliente. |

## Recomendaciones operativas

1. Rota `BOT_TOKEN`, `HPROXY_API_KEY`, `NOWPAYMENTS_API_KEY` e `NOWPAYMENTS_IPN_SECRET` si
   sospechas fuga. **Rotación urgente**: el token de GitHub usado para el push inicial fue
   compartido en chat; revocarlo tras verificar el repositorio.
2. Activa el bloqueo por IP de la clave HProxy en su dashboard (opcional, soportado por el proveedor).
3. Copias de seguridad diarias (`scripts/backup.sh`) y prueba de restauración mensual.
4. Revisa `audit_logs` y las alertas de firma IPN inválida (se notifican a `ADMIN_IDS`).

## Alcance de soporte

Se cubre el código de este repositorio. Vulnerabilidades de proveedores (HProxy,
NOWPayments) deben reportarse a sus canales oficiales.
