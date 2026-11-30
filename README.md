# HacheProxy — v1.2.0

Bot profesional de **Telegram** para la comercialización legítima de proxies mediante un
modelo de **reventa bajo demanda** (estilo dropshipping), con proveedor **HProxy** y
pagos en criptomonedas vía **NOWPayments**.

- Versión: 1.2.0 (ver `VERSION`)
- Plataforma: Telegram (aiogram 3.x) · API interna: FastAPI
- Base de datos: PostgreSQL (SQLAlchemy async + Alembic)
- Sistema objetivo: Ubuntu 24.04 LTS · funcionamiento 24/7 con Docker Compose
- Idioma: español · Moneda comercial: USD (dinero operado en céntimos enteros)

> **Estado comercial**: el proyecto se entrega con `LIVE_ORDERS_ENABLED=false` y
> proveedores en modo simulado. No hay operaciones reales hasta que completes la
> aprobación de revendedor con HProxy, configures tus claves y actives el gate
> comercial desde el panel (ver "Activación a producción").

---

## Arquitectura en 1 minuto

```
Telegram (long polling o webhook)
        │
   Bot aiogram 3.x ── middlewares: rate limit → sesión DB → usuario
        │                                  │
        ├── Services: precios · catálogo · pedidos · pagos · libro contable
        │        │
        │        ├── HProxy API (/api/v1)   ← X-API-Key + X-Reseller-Customer-Id + Idempotency-Key
        │        └── NOWPayments API (v1)   ← x-api-key + IPN firmado HMAC-SHA512
        │
   FastAPI :8000 ── /health · /webhook/nowpayments · /webhook/telegram (opcional)
        │
   Conciliador (asyncio) ── re-verifica pagos, polling de órdenes, expira pendientes,
                             balance del proveedor, sincronización de catálogo
        │
   PostgreSQL 16 (12 tablas, libro contable inmutable)
```

Modelo de dinero (verificado en la documentación de HProxy):

1. El cliente paga TU precio (costo negociado × recargo) en cripto vía NOWPayments.
2. El pago se **verifica contra la API oficial** (webhook firmado + consulta `GET /invoice|/payment`).
3. Se abona crédito al cliente final en HProxy (`PUT /customer/credit`, idempotente por `request_id`).
4. Se crea la orden como ese cliente (`POST /orders` con `Idempotency-Key`): HProxy cobra
   a tu balance la tarifa negociada y descuenta el crédito en la misma transacción.
5. Se entrega: planes per-GB (`GET /plans` + `POST /plans/{id}/generate`) o IPs dedicadas
   (`GET /proxies?order_id=`). Todo el ciclo queda en el libro contable.

---

## Menús

**Cliente**: 🛒 Comprar proxies · 📦 Mis productos · 💳 Pagos y facturas · 🧾 Historial de pedidos · 👤 Mi cuenta · 🛟 Soporte (con contacto directo vía `SUPPORT_USERNAME`) · 📖 Guía de uso · 📜 Términos

Cada pantalla tiene salida («‹ Volver» / «‹‹ Menú principal»), todo flujo con pasos se puede cancelar, `/cancel` corta cualquier operación y las funciones simuladas se identifican como tales.

**Administrador** (`/admin`, solo `ADMIN_IDS`): 📊 Dashboard (ingresos hoy/7d/30d, bruto/neto, costos, comisiones) · 🚨 Incidencias (pedidos en revisión, tickets con Responder/Cerrar, reportes de abuso) · 🧮 Precios y recargos · 🗂 Catálogo (habilitar/recargo por producto) · 👥 Clientes (suspender con motivo / reactivar) · 🔧 Mantenimiento (LIVE_ORDERS con pre-vuelo de solo lectura, balance simulado/comercial, sincronización, prueba de credenciales con sondeo de ambos entornos de NOWPayments y GET /me de HProxy) · 📤 Exportar CSV · 📝 Auditoría

---

## Inicio rápido (desarrollo)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # sin claves → modo mock completo (sin dinero real)
python -m app.main            # API en :8000 + conciliador (bot deshabilitado sin BOT_TOKEN)
pytest                        # 153 pruebas (1 omitida: PostgreSQL real)
```

Sin claves API todo funciona en **modo mock** (catálogo y facturas simuladas, claramente
marcadas como demo). Esto permite probar el flujo completo de punta a punta sin riesgo.

## Despliegue en VPS (Ubuntu 24.04)

```bash
sudo bash scripts/install.sh    # instala Docker si falta, crea .env, genera secretos
nano .env                       # completa credenciales
sudo bash scripts/install.sh    # build + up + migraciones
# HTTPS para webhooks: ver deploy/nginx.conf + certbot
# Backups diarios: cron con scripts/backup.sh
```

Detalles en `docs/instalacion.md`. Consumo estimado: app ~120 MB + PostgreSQL ~200 MB
(configuración ajustada incluida en docker-compose para VPS de 1-2 GB).

---

## Seguridad financiera (resumen)

- Dinero **siempre** en céntimos enteros; `Decimal` para cálculos; nunca `float`.
- Transiciones de estado atómicas (`UPDATE ... WHERE status=...`): pedidos simultáneos no duplican efectos.
- IPN: firma HMAC-SHA512 oficial obligatoria + token en la ruta + deduplicación por hash.
- El importe y estado del pago se **re-verifican contra la API** de NOWPayments antes de aprovisionar (`GET /v1/payment/{id}`; los endpoints del cliente están verificados contra la documentación oficial).
- **Funciona con o sin dominio**: sin `PUBLIC_BASE_URL` se emiten pagos directos (dirección fija + importe exacto) conciliables por consulta; con dominio HTTPS, facturas alojadas con página de pago + IPN firmado.
- Pagos parciales → revisión humana; nunca se entregan productos por pagos incompletos.
- Aprovisionamiento con `Idempotency-Key` estable: reintentos nunca cobran dos veces.
- Deriva de precio: si el costo vigente supera la tolerancia, el pedido se detiene y pasa a revisión.
- Libro contable inmutable: correcciones solo con movimientos compensatorios auditados.
- Gate comercial `LIVE_ORDERS_ENABLED` + alertas de saldo insuficiente del proveedor.

Documentación completa: [`docs/`](docs/).

## Licencia

Propietaria. © 2026 HacheJotaDev.
