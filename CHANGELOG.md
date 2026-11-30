# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).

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
