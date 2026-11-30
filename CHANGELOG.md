# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).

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
