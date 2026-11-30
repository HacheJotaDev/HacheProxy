# Informe de entrega — HacheProxy v1.1.0

Fecha: 2026-11-30 · Reemplaza a la v1.0.2 (instalada en la VPS).
Vistas previas de las pantallas: [`vista-previa-pantallas-v1.1.0.md`](vista-previa-pantallas-v1.1.0.md).

---

## 1. Resumen

Rediseño profesional integral de la interfaz del bot y auditoría completa del
proyecto con un **cliente simulado de Telegram que recorre todos los menús y
pulsa cada botón** contra el dispatcher real (middlewares, FSM y base de datos
incluidos). La auditoría destapó **fallos críticos de la 1.0.2** que las
pruebas existentes no cubrían (detallados abajo), entre ellos un panel de
administración que no respondía a nada y un flujo de compra per-IP roto desde
el primer clic. Todo se corrigió y quedó protegido con pruebas de regresión.

- Suite: **78 → 122 pruebas pasando** (+1 omitida, ver limitaciones), sin
  eliminar ni una sola prueba original.
- Sin migraciones nuevas, sin cambios en `.env`/`config.local`, sin tocar
  volúmenes ni secretos; `scripts/update.sh` funciona igual que antes.
- `LIVE_ORDERS_ENABLED=false` y proveedores simulados por defecto, intactos.

## 2. Errores encontrados y corregidos

### Críticos (funciones que NO respondían en producción)

| ID | Hallazgo | Corrección |
| --- | --- | --- |
| BUG-125 | **Panel administrativo muerto**: `AdminFilter` declaraba `__call__(self, event, data)`; aiogram 3 invoca los filtros como `filter(event, **data)` y `data` nunca llegaba → `TypeError` en cuanto se evaluaba cualquier botón del panel. Las pruebas 1.0.x pasaban porque llamaban al filtro con dos argumentos posicionales. | Firma corregida a `__call__(self, event, user=None, settings=None)`; pruebas actualizadas a la convención real + pruebas de pulsación admin/cliente contra el dispatcher. |
| BUG-126 | **Flujo per-IP roto**: el teclado de periodos empaquetaba `arg="PAIS:DIAS"`; aiogram prohíbe el separador `:` dentro de los valores (`ValueError` al empaquetar). Elegir país fallaba siempre con excepción silenciosa. | Codificación interna `PAIS.DIAS`; regresión en pruebas de flujo completo per-IP + invariante en `test_ui_system.py`. |
| BUG-124 | **La aceptación de condiciones nunca se guardaba**: `users.accept_terms(...)` es una corrutina y se llamaba sin `await`; `terms_accepted_version` quedaba siempre nulo. | `await` añadido; se verifica la persistencia en el recorrido de compra. |
| BUG-101/102 | **NameError** en «Recargo» de producto y «Suspender» cliente del panel: `state` sin declarar en la firma del handler. | `state: FSMContext` inyectado correctamente; regresiones completas de ambos flujos. |
| BUG-128 | **Bucles infinitos** en el flujo per-IP: elegir país volvía a mostrar la pantalla de países y elegir periodo la de periodos; nunca se llegaba a la cantidad. «Elegir cantidad» per-GB saltaba además directo a la cotización sin mostrar el selector. | Flujo rehecho: ficha → país → periodo → cantidad → cotización. |

### Resto de la auditoría (BUG-101…129, extracto por área)

| Área | Hallazgos |
| --- | --- |
| Navegación | Pantallas sin salida (guía, términos, cuenta, soporte, auditoría, cancelación) [BUG-106]; selecciones caducadas sin retorno [BUG-110]; importe mínimo de cripto dejaba la compra en callejón [BUG-129]; ticket sin cancelación posible. |
| FSM | `/start`, `/help`, «Menú principal» y las secciones del panel no limpiaban estados a medias [BUG-107/108]: el siguiente texto del usuario se lo tragaba el flujo anterior (incluso se podía aplicar como ajuste de admin). Añadido `/cancel` como salida universal. |
| Concurrencia | Doble clic en «Aceptar» podía crear dos pedidos con dos facturas → nuevo `BusyGuardMiddleware` (un callback en vuelo por usuario, con aviso) [BUG-109]. |
| Excepciones | Sin gestión global: un handler que fallaba dejaba al usuario con el spinner eterno → nuevo `app/bot/error_handling.py` (toast al usuario, notificación real a los admins, log con secretos redactados) [BUG-113]. Entrada de cantidad sin capturar `PricingError` [BUG-111]. |
| Callbacks | Doble respuesta del callback en ~8 acciones del panel (recursiones) que Telegram rechazaba con `QUERY_ID_INVALID` [BUG-127]; producto inexistente sin guard [BUG-103]; periodo no numérico aceptado [BUG-103]; `invoice_id` nulo rompía la lista de facturas [BUG-104]. |
| Rate limit | Exceso silencioso en callbacks (spinner eterno) → ahora responde un toast [BUG-114]; y el diccionario de usuarios crecía sin límite en RAM → depuración periódica [BUG-122]. |
| Datos | Historial de líneas generadas sin límite dentro de la entrega (blob JSON) [BUG-116]; `admin_value_input` con dos mensajes por entrada y posible confirmación parcial → un mensaje con teclado de retorno y `rollback` en error [BUG-115]. |
| Interfaz | HTML en etiqueta de botón (`<b>5 GB</b>` literal) [BUG-105]; `SUPPORT_USERNAME` configurado pero nunca mostrado [BUG-112]; marca inconsistente «HJ Proxy Store»/HacheProxy [BUG-118]; dashboard ilegible [BUG-119]; «Ver» del historial ejecutaba verificación contra la API sin decirlo [BUG-120]; `<a href="">` posible [BUG-123]; teclado `noop()` muerto [BUG-121]. |

El detalle completo, con explicación de cada fallo y su corrección, está en
[`CHANGELOG.md`](../CHANGELOG.md) (entrada 1.1.0).

## 3. Resultados reales de las validaciones

Ejecutadas en este entorno (Python 3.12.16, aiogram 3.34.0, SQLAlchemy 2.0.x):

| Validación | Resultado |
| --- | --- |
| `pytest` (suite completa) | **122 passed, 1 skipped, 0 failed** (8.2 s) |
| Pruebas originales de la 1.0.2 | **78/78 siguen pasando** (1 aserción extendida por comportamiento nuevo: el aviso de modo simulado en la bienvenida) |
| `pyflakes app/` (variables sin definir, imports) | **0 avisos** |
| `alembic upgrade head` (cadena de migraciones) | **OK** (0001, sin cambios; en SQLite) |
| Arranque completo + `/health` | **status=ok, versión 1.1.0** (esquema + defaults + conciliador reales) |
| Coherencia de versión | `VERSION`, `app/__init__.py`, `pyproject.toml` = **1.1.0** |

Desglose de las 44 pruebas nuevas:

- `tests/integration/tg_client.py` — cliente simulado (arnés reutilizable).
- `tests/integration/test_simulated_client.py` (14) — recorridos de cliente:
  menús completos, soporte con contacto y ticket, compra per-GB íntegra,
  flujo per-IP con cancelación en cada paso, cantidad manual válida/inválida,
  **doble clic concurrente en «Aceptar»** (un solo pedido en BD), cliente sin
  acceso al panel, usuario suspendido, **recuperación ante excepción de
  handler**, limpieza de FSM con `/start`, callbacks caducados/corruptos,
  monedas y mínimo de pago, pedido pagado en productos/historial.
- `tests/integration/test_admin_panel_simulated.py` (9) — panel completo por
  secciones, ajustes con valores, **regresiones BUG-101/102/125**,
  incidencias (reintentar/reembolsar/ticket/abuso), navegación que corta
  entradas pendientes.
- `tests/unit/test_ui_system.py` (9) — invariantes: `callback_data` ≤ 64
  bytes, sin HTML en botones, textos ≤ 4096, salidas presentes, marca
  coherente, avisos de simulación identificables.
- `tests/unit/test_busy_and_ratelimit.py` (6) — anti doble-clic y rate-limit
  (toast + purga de memoria).
- `tests/unit/test_migrations_static.py` (3) — sin defaults enteros en
  Boolean (familia BUG-001) y cadena de migraciones lineal.
- `tests/integration/test_boot_health.py` (3) — arranque real + health ok /
  degradado honesto + esquema y defaults idempotentes.

## 4. Limitaciones documentadas

1. **PostgreSQL 16 real**: la prueba de migraciones contra PostgreSQL
   (`test_postgres_migrations.py`) requiere `TEST_POSTGRES_URL` con una base
   vacía. Este entorno de auditoría no dispone de PostgreSQL, Docker ni
   permisos de root, así que **no se ha ejecutado en esta pasada**. Mitigado
   con: (a) la regresión estática equivalente sin PG, (b) la cadena
   `alembic upgrade head` verificada en SQLite, y (c) que **v1.1.0 no añade
   ninguna migración** (el esquema 0001 de 1.0.1, ya validado contra
   PostgreSQL 16 en su momento, se mantiene intacto). Recomendación: ejecutar
   `scripts/validate-pg.sh` en la VPS tras el `update.sh` como hasta ahora.
2. **aiogram responde el callback una sola vez** por diseño; los toasts del
   anti doble-clic y del rate-limit pueden perderse si el update llega con
   retraso (no afecta a la operación, solo al aviso).
3. `pyflakes` deja 7 avisos en `tests/` preexistentes e intencionales: un
   import con efecto (`app.db.models`, marcado `noqa`), variables locales
   cuya creación tiene efecto (apertura de sesiones) y el falso positivo de
   `asyncpg` en una anotación entre comillas ya guardada con
   `# type: ignore`. `app/` queda a cero.
4. Las 122 pruebas usan SQLite + proveedores simulados (mock): ningún pago,
   compra ni aprovisionamiento real se ejecutó, según lo pedido.

## 5. Archivos modificados y nuevos

**Rediseño (modificados)**: `app/bot/texts.py`, `app/bot/keyboards.py`,
`app/bot/utils.py`, `app/bot/middlewares.py`, `app/bot/handlers/{__init__,
start,account,billing,products,purchase,admin,admin_ops}.py`,
`app/main.py`, `app/api/main.py`, `app/services/orders.py` (tope del
historial), `app/services/payments.py` (marca en factura).

**Nuevos**: `app/bot/error_handling.py` (manejo global de errores),
`tests/integration/tg_client.py` + 2 archivos de recorrido simulado,
`tests/unit/test_ui_system.py`, `tests/unit/test_busy_and_ratelimit.py`,
`tests/unit/test_migrations_static.py`, `tests/integration/test_boot_health.py`,
`docs/vista-previa-pantallas-v1.1.0.md`, este informe.

**Versionado y docs**: `VERSION`, `app/__init__.py`, `pyproject.toml` (1.1.0),
`CHANGELOG.md` (entrada 1.1.0 completa), `README.md`, `docs/manual-administrador.md`.

**Limpieza de auditoría** (imports muertos detectados por pyflakes en
`app/services/container.py`, `scheduler.py`, `settings_service.py`,
`payments.py`, `app/integrations/hproxy/__init__.py`, `purchase.py`).

**Sin cambios**: `.env`, `config.local`, `alembic/versions/`, `docker-compose.yml`,
`Dockerfile`, `scripts/*` (update.sh intacto), `deploy/*`.

## 6. Seguridad y compatibilidad verificadas

- Autorización doble: `AdminFilter` en comandos y callbacks del panel
  (probado con pulsaciones de un cliente normal: nada responde).
- `.env` y `config.local` sin tocar; `ADMIN_IDS` y `SUPPORT_USERNAME`
  provienen solo del entorno (el username aparece en la pantalla de soporte
  mediante `t.me/…`; el ID admin no se muestra en ninguna pantalla pública).
- **Privacidad**: los valores personales (`ADMIN_IDS`, `SUPPORT_USERNAME`)
  NO aparecen en ningún archivo del árbol actual (verificado con grep sobre
  todo el repo; las pruebas usan IDs y usuarios neutrales). Nota importante:
  esos valores ya figuraban en archivos de pruebas de las versiones
  anteriores publicadas (v1.0.0–v1.0.2), por lo que **permanecen en el
  historial de Git**. Si se quiere eliminar del historial (p. ej. con
  `git filter-repo` + force-push), es una decisión del propietario del repo
  que no se ha tomado en solitario aquí porque reescribe la historia pública.
- El aviso «el equipo fue notificado» ahora es cierto: el manejador de
  errores notifica de verdad a los administradores vía `notifier`.
- Memoria: el único estado nuevo es un set de IDs en vuelo (despreciable) y el
  limitador de peticiones ahora se depura (menos RAM sostenida que 1.0.2).
