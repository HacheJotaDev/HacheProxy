# Informe de pruebas — HJ Proxy Store v1.0.0

Fecha: 2026-11-30 · Framework: pytest 8 + pytest-asyncio (modo auto) · Entorno: SQLite
temporal por prueba con proveedores **mock** (sin dinero real, sin llamadas externas).

## Resultado global

```
50 passed, 0 failed  (pytest tests/)
```

## Cobertura por requisito (sección 14 del pliego)

| Requisito | Prueba | Archivo |
| --- | --- | --- |
| Cálculo correcto de precios / recargo 100% | `test_markup_100_doubling_spec_examples` (0.50→1.00, 1.25→2.50, 3.00→6.00, 10.00→20.00) | unit/test_pricing.py |
| Recargos personalizados | `test_custom_markup` (75%, 12.5%, 0%) | unit/test_pricing.py |
| Redondeos monetarios | `test_rounding_half_up_to_cent`, `test_price_with_fees_rounds_up`, `test_decimal_to_cents_and_format` | unit/test_pricing.py |
| Cantidades mínimas / máximas | `test_quantity_bounds` | integration/test_order_flow.py |
| Anti doble recargo | `test_quote_resale_cost_has_no_double_markup` | unit/test_pricing.py |
| Beneficio mínimo | `test_min_profit_guard_blocks_marginless_sale_with_fees` | unit/test_pricing.py |
| Validación de pagos (API oficial) | `test_manual_check_uses_official_api` | integration/test_ipn.py |
| Firmas inválidas | `test_signature_rejects_tampering/_wrong_secret/_missing`, `test_invalid_signature_rejected` (end-to-end) | unit + integration |
| Algoritmo IPN oficial | `test_signature_matches_official_reference` (implementación de referencia independiente) | unit/test_nowpayments_signature.py |
| Pagos duplicados | `test_duplicate_webhook_is_noop` (un solo asiento de ingreso) | integration/test_ipn.py |
| Pagos parciales | `test_partial_payment_goes_to_review` (revisión + alerta, sin entrega) | integration/test_ipn.py |
| Pagos vencidos / reembolsados | `test_expired_payment_cancels_order`, `test_refund_records_ledger_entry` | integration/test_ipn.py |
| Pedidos simultáneos | `test_concurrent_ipn_and_manual_check_idempotent` (un solo resultado financiero) | integration/test_recovery.py |
| Cambios de precios (deriva) | `test_price_drift_stops_provisioning`, `test_price_drift_within_tolerance_proceeds` | integration/test_provider_failure.py |
| Saldo insuficiente | `test_insufficient_provider_balance` (402 → revisión + alerta), `test_low_balance_alert` | provider_failure + catalog_mock_export |
| Fallos del proveedor | `test_provider_failure_goes_to_review_no_blind_retry` | integration/test_provider_failure.py |
| Resultado incierto sin doble cobro | `test_uncertain_outcome_retry_uses_same_idempotency_key` (misma Idempotency-Key) | integration/test_provider_failure.py |
| Recuperación tras reinicios | `test_reconciler_recovers_paid_invoice_after_restart`, `test_reconciler_cancels_stale_orders`, `test_provisioning_poll_completes_delayed_order` | integration/test_recovery.py |
| Idempotencia de orden/credit en proveedor | `test_mock_order_idempotency`, `test_mock_credit_idempotent` | integration/test_catalog_mock_export.py |
| Autorización administrativa | `test_admin_filter_blocks_non_admins` | integration/test_auth_isolation.py |
| Aislamiento entre clientes | `test_client_isolation` | integration/test_auth_isolation.py |
| Suspensión y reportes de abuso | `test_suspension_flow`, `test_abuse_report_lifecycle`, `test_support_tickets` | integration/test_auth_isolation.py |
| Límites de compra | `test_purchase_limits`, `test_amount_limit_blocks` | integration/test_order_flow.py |
| Montos mínimos dinámicos | `test_min_amount_for_selected_currency`, `test_disabled_currency_rejected` | integration/test_order_flow.py |
| Gate comercial (LIVE_ORDERS) | `test_gate_disabled_sends_paid_order_to_review` | integration/test_order_flow.py |
| Catálogo dinámico | `test_catalog_sync_creates_disabled_products`, `test_catalog_sync_is_idempotent_and_detects_removal` | integration/test_catalog_mock_export.py |
| Flujo comercial completo | `test_full_happy_path` (pedido→pago→aprovisionamiento→entrega→libro contable→balance) | integration/test_order_flow.py |
| Exportación | `test_export_csv` | integration/test_catalog_mock_export.py |
| Reembolso admin con revocación de crédito | `test_admin_refund_revokes_credit` | integration/test_provider_failure.py |

## Pruebas de infraestructura (fuera de pytest)

- **Smoke test de la aplicación real**: `python -m app.main` con SQLite → `/health` responde
  `{"status":"ok","version":"1.0.0",…}`; endpoint IPN sin secreto responde **503**
  (rechazo seguro); parada con SIGTERM ordenada.
- **Migración Alembic**: `alembic upgrade head` sobre base vacía → las 12 tablas creadas.

## Límites de las pruebas

- Todo el flujo se ejercita contra **mocks** que reproducen los comportamientos financieros
  relevantes (idempotencia, 402, estados), NO contra las APIs reales: la integración real
  queda pendiente de claves y aprobación comercial (sección "Activación a producción" de
  docs/instalacion.md).
- PostgreSQL se ejercita vía migración y health check; el conjunto completo corre en SQLite
  por reproducibilidad. Las características usadas (JSON portable, transiciones atómicas)
  son compatibles con ambos motores.

## Errores encontrados y corregidos durante el desarrollo

1. Extra asyncio de SQLAlchemy ausente (`SQLAlchemy[asyncio]`) → requirements corregidos.
2. `AdminFilter` importado antes de definir `BaseFilter` → import corregido.
3. `order_user_telegram_id` no async (coroutine nunca esperada) → servicio async único.
4. `handle_ipn` sobrescribía la clave `status` del resultado → separación de claves.
5. Pago parcial desde `awaiting_payment` no transicionaba → `_to_review` ampliado.
6. Semántica de `cost_is_final_resale` incorrecta: `yourCostCents` es costo negociado →
   recargo aplicable (guardia conservada para precios finales).
7. Filtro de conciliación no capturaba `payment_status IS NULL` → `is_(None) | in_(…)`.
8. Comparación de fechas naive/aware en el catálogo → normalización de tz.
9. `ProviderTransaction.description` faltante en modelo y migración → añadido.
10. Mock sin límite de $5,000 por movimiento de crédito → validación añadida (paridad).

---

## Validación sobre PostgreSQL 16 real (v1.0.1 — BUG-001)

### Por qué las 50 pruebas anteriores no detectaron la incompatibilidad

Causa doble, documentada para evitar recurrencia:

1. **Motor distinto**: la suite estándar corre sobre SQLite (`sqlite+aiosqlite`), que acepta
   `DEFAULT 1` en columnas `BOOLEAN` por su tipado dinámico. PostgreSQL aplica tipado estricto
   y rechaza un entero como default de booleano (`DatatypeMismatchError`, SQLSTATE 42804).
2. **Las pruebas no ejecutaban Alembic**: `tests/conftest.py` crea el esquema con
   `Base.metadata.create_all` desde los modelos, que eran correctos. La migración 0001
   defectuosa nunca se ejecutó en pruebas; solo falló en la VPS real (Dockerfile:
   `alembic upgrade head` previo al arranque).

### Reproducción (entorno aislado, PostgreSQL 16.16 real)

- Migración original v1.0.0 sobre BD vacía `hj_repro`:
  `sqlalchemy.exc.ProgrammingError: column "cost_is_final_resale" is of type boolean but
  default expression is of type integer` — el mismo error de la VPS.
- Rollback transaccional verificado tras el fallo: 0 tablas y sin `alembic_version`
  (PostgreSQL DDL transaccional) → la recuperación de una instalación afectada es limpia.

### Corrección y validación (v1.0.1)

- Defaults corregidos con `sa.true()`/`sa.false()` en las 6 columnas booleanas de la
  migración (products×3, pricing_rules.enabled, payments.is_final,
  webhook_events.signature_valid) y `server_default` equivalente añadido a los modelos.
- `alembic upgrade head` sobre `hj_repro` (la BD donde falló): OK, `alembic_version=0001`.
- Auditoría `information_schema.columns` (`data_type='boolean'`): 7 columnas, defaults solo
  `true`/`false`/`NULL`; **0 defaults enteros**.
- Round-trip `downgrade base` → `upgrade head`: OK.
- Smoke ORM sobre PG: sincronización de catálogo, usuario, ledger (INTEGER céntimos),
  webhook con payload JSONB, defaults booleanos aplicados en INSERT explícito.
- Arranque completo (secuencia del contenedor: `alembic upgrade head` + `python -m app.main`,
  `APP_ENV=production`): `{"status":"ok","version":"1.0.1","app_env":"production",
  "hproxy_mode":"mock","np_sandbox":true}`.
- Guarda de regresión permanente: `tests/integration/test_postgres_migrations.py`
  (se ejecuta con `TEST_POSTGRES_URL`; omitida en la suite SQLite) + orquestador
  `scripts/validate-pg.sh` (`--docker` con postgres:16-alpine, `--host`).
- Suite estándar tras la corrección: **50 passed, 1 skipped** (la prueba PG sin servidor).

### Auditoría de otros riesgos SQLite→PostgreSQL (sin hallazgos)

- SQL crudo: solo `SELECT 1` (portable). Sin `strftime`, `PRAGMA`, operadores JSON
  (`->>`, `json_extract`), ni `ILIKE` en SQL literal.
- Sin `ON CONFLICT`/upserts de dialecto; SQLAlchemy compila todos los statements.
- `server_default="0"/"1"` restantes corresponden a columnas INTEGER (correctos en PG).
- JSON portátil verificado: `JSONType()` usa variante `JSONB` en PostgreSQL (modelos y
  migración idénticos).
- Money en INTEGER céntimos y `Numeric(20,8)` — sin cambios; sin floats en DDL.
