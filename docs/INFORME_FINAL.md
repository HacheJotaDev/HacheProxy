# INFORME FINAL — HJ PROXY STORE v1.0.0

Fecha: 2026-11-30 · Repositorio: https://github.com/HacheJotaDev/HacheProxy

## 1. Componentes implementados

| Componente | Estado | Notas |
| --- | --- | --- |
| Núcleo comercial (precios, catálogo, pedidos) | ✅ Completo | Decimal/céntimos, recargo 100% por defecto, precedencia global→categoría→producto, suelo de precio, beneficio mínimo, absorción de comisiones, anti doble recargo |
| Integración HProxy (revendedor) | ✅ Código completo · ⚠️ sin probar contra API real | Endpoints verificados en documentación oficial; modo mock + modo live; idempotencia y crédito idempotente; polling de órdenes |
| Integración NOWPayments | ✅ Código completo · ⚠️ sin probar contra API real | Facturas USD, mínimos dinámicos, criptos, IPN con firma oficial HMAC-SHA512, verificación por API, sandbox/producción |
| Flujo comercial completo (11 pasos del pliego) | ✅ Implementado y probado (mock) | Aceptación de términos registrada con versión; gate comercial LIVE_ORDERS_ENABLED |
| Menús de cliente (Telegram) | ✅ Completo | Menú del pliego sin botones redundantes; aislamiento estricto por usuario |
| Panel de administrador | ✅ Completo | Dashboard financiero, precios, catálogo, clientes, incidencias, mantenimiento, exportación CSV, auditoría; autorización por ID |
| Base de datos | ✅ Completa | 12 tablas normalizadas, índices y claves únicas, Alembic async, libro contable inmutable con movimientos compensatorios |
| Seguridad financiera | ✅ Implementada | Transiciones atómicas, deduplicación de webhooks, verificación oficial de pagos, parciales→revisión, sin reintentos ciegos de resultado desconocido |
| Seguridad general | ✅ Implementada | Variables de entorno, rate limiting, escape de entrada, cifrado opcional Fernet, auditoría, webhook con token+firmas |
| Despliegue VPS 1-2 GB | ✅ Preparado | Dockerfile + Compose (PostgreSQL ajustado), install/backup/restore/update, Nginx+certbot, logrotate, health checks, restart policies |
| Documentación | ✅ Completa | README, CHANGELOG, VERSION, SECURITY, arquitectura, instalación, APIs, manual admin, recuperación, informe de pruebas, condiciones de uso |
| Pruebas automatizadas | ✅ 50/50 verdes | Unitarias + integración con mocks; smoke test real (health/IPN) y migración Alembic verificadas |

## 2. Pruebas ejecutadas

- `pytest tests/` → **50 passed, 0 failed** (detalle completo en `docs/informe-pruebas.md`).
- Smoke test de la aplicación real: arranque, `/health` OK, IPN rechaza sin secreto (503),
  apagado ordenado con SIGTERM.
- `alembic upgrade head` → 12 tablas creadas sobre base vacía.
- Sin compras reales ni dinero: prohibido por el pliego y respetado (mocks + sandbox flags).

## 3. Errores corregidos durante el desarrollo

10 incidencias detectadas y corregidas con prueba (lista en `docs/informe-pruebas.md`,
sección final): desde `SQLAlchemy[asyncio]` y la semántica de `yourCostCents` hasta la
transición de pagos parciales y el filtro de conciliación con estados NULL.

## 4. Limitaciones pendientes

1. **Integración real sin verificar**: toda la lógica se probó con mocks que reproducen los
   comportamientos financieros relevantes. Ninguna afirmación de "integración real
   funcionando" se hace sobre tests con mocks — falta ejecutar contra HProxy y NOWPayments
   con claves reales (sandbox primero).
2. **Aprobación comercial de HProxy pendiente**: el acceso de revendedor se concede tras
   solicitud; sin él no hay rate card ni clave con `act_as_reseller_customer`.
3. **Webhooks de HProxy no integrados**: mecanismo de registro/firma no verificable en la
   fuente pública; v1 usa polling de `GET /orders/{id}` (seguro, sin pérdida de garantías).
4. **Reembolsos en NOWPayments manuales**: se registran y trazan en el bot; la ejecución
   del reembolso se hace en el panel de NOWPayments (evita movimientos automáticos con
   resultado incierto). Mejora futura: payouts API.
5. **FSM en memoria**: las conversaciones interrumpidas por reinicio se pierden (ningún
   dato financiero depende de la FSM). Mejora futura: storage Redis/DB.
6. **Formato exacto de respuestas de HProxy**: se guardan crudas (JSONB) y se interpretan
   de forma tolerante; confirmar formas reales al activar el modo live.

## 5. Requisitos para activar producción

1. Solicitud y aprobación como revendedor en HProxy; rate card negociada.
2. Clave de revendedor (`act_as_reseller_customer`) en el dashboard de negocio; ideal con
   bloqueo por IP.
3. Cuenta NOWPayments de producción: `NOWPAYMENTS_API_KEY` + `NOWPAYMENTS_IPN_SECRET`;
   probar primero en sandbox.
4. Despliegue en VPS (docs/instalacion.md): dominio HTTPS para webhooks, backups programados.
5. Configurar `.env` completo (`APP_ENV=production`, `PUBLIC_BASE_URL=https://…`,
   `DATABASE_URL` PostgreSQL, `NOWPAYMENTS_SANDBOX=false`).
6. Sincronizar catálogo, habilitar productos aprobados, ajustar recargos y beneficio mínimo.
7. Recargar balance del revendedor y fijar umbral de alerta.
8. Ejecutar un pedido end-to-end en sandbox/live con montos mínimos y verificar:
   factura → IPN firmado → verificación API → crédito → orden → entrega → libro contable.
9. Solo entonces: panel → Mantenimiento → **Aprovisionamiento real ON**
   (`live_orders_enabled=true`).
10. Rota el token de GitHub usado para el push inicial (se compartió en el chat).

## 6. Independencia y cumplimiento

- Proyecto 100% independiente de BotUlp: no se leyó ni modificó ningún proyecto existente;
  no se reutilizaron credenciales ni arquitecturas ajenas.
- Cumplimiento: modelo de reventa contemplado explícitamente por HProxy (white-label con
  pasarelas propias incluyendo NOWPayments); condiciones de uso anti-abuso incluidas; sin
  funcionalidades de evasión de controles; canal de reportes de abuso implementado.
