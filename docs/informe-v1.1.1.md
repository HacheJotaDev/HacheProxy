# Informe de entrega — HacheProxy v1.1.1

Fecha: 2026-11-30 · Reemplaza a la v1.1.0 (commit `cd4926c`).
Incidente investigado: «NOWPayments 403 en POST /invoice: Invalid api key».

---

## 1. Causa raíz

**Tu clave API no es inválida: se estaba enviando al entorno equivocado.**

- NOWPayments opera **dos entornos independientes**: sandbox
  (`api-sandbox.nowpayments.io`) y producción (`api.nowpayments.io`), con
  credenciales propias para cada uno. Es un patrón consistente en toda su
  documentación: el espacio oficial de NOWPayments en Postman mantiene
  colecciones separadas («NOWPayments API» y «NOWPayments API Sandbox»,
  documenter.getpostman.com/view/7907941), la clave se genera desde el panel
  de la cuenta asociada a un entorno (nowpayments.io/help/dashboard/how-to-create-an-api-key)
  y las integraciones documentadas indican que la clave de pruebas solo sirve
  contra `api-sandbox` (p. ej. la documentación de integración del plugin de
  Bubble para NOWPayments: «Add new key → Environment: For testing, set it to:
  api-sandbox. To use live…»).
- La clave que configuraste se generó en el **panel comercial (producción)**,
  pero el bot apuntaba al **entorno sandbox**: `NOWPAYMENTS_SANDBOX=true` es el
  valor por defecto (`.env.example` y `scripts/install.sh` lo ponen así para
  pruebas sin dinero).
- Resultado observado en tus logs: el sandbox no conoce tu clave de producción
  y responde **403 «Invalid api key»** en `POST /invoice`, aunque esa misma
  clave funciona perfectamente contra `api.nowpayments.io`.

**Corrección operativa (la aplicas tú, en tu `.env`):**

```
NOWPAYMENTS_SANDBOX=false
```

Tras actualizar y reiniciar, verifica sin riesgo desde el bot:
`/admin → Mantenimiento → 🔐 Probar credenciales` (solo lectura: no crea
facturas, pagos ni pedidos). Debe mostrar «✅ autenticación correcta» y
«Entorno configurado: producción (https://api.nowpayments.io/v1)». Todo el
resto de este informe son las mejoras de seguridad y diagnóstico para que
este tipo de incidente sea imposible de confundir y no deje residuos.

## 2. Qué se corrigió y añadió en el código

| Cambio | Detalle |
| --- | --- |
| **Nueva `PaymentAuthError`** (payments.py) | Distingue 401/403 (autenticación/entorno) del resto de errores de la pasarela; lleva el entorno configurado en el diagnóstico. |
| **Fin de los pedidos colgados** (purchase.py) | Si la factura no se puede crear (403, rechazo o error), el pedido se **cancela** (transición atómica + `order.aborted_invoice_failure` en auditoría). Antes quedaba en `awaiting_payment` sin factura: ocupaba el límite de pedidos abiertos y no tenía salida. |
| **Mensaje comprensible al cliente** | «⚠️ La pasarela de pagos no está disponible… tu pedido quedó cancelado y no se ha cobrado nada. Ya puedes repetir la compra». Sin códigos técnicos, sin jerga, sin credenciales. |
| **Diagnóstico técnico al admin, sanitizado** | Alerta con número de pedido, HTTP, entorno configurado y pista de corrección («la clave puede pertenecer a otro entorno; revisa NOWPAYMENTS_SANDBOX»). **Nunca** el valor de la clave (verificado con regresiones). |
| **«Probar credenciales» (solo lectura)** | `/admin → Mantenimiento`: comprueba NOWPayments y HProxy con GET autenticados; muestra entorno + URL base y, ante 401/403, la pista del desajuste. Sin efectos colaterales (regresión que cuenta facturas/pagos/pedidos creados: cero). |
| **Entorno visible siempre** | Arranque: «NOWPayments: cliente REAL · entorno=sandbox|producción (URL…)». `validate_runtime()` avisa de la regla clave↔entorno siempre que hay clave. `Settings.nowpayments_environment` como etiqueta legible. |
| **Aislamiento con el proyecto hermano** | Un IPN con firma válida (secreto compartido) pero factura de otro proyecto se ignora (`unknown_payment`) sin tocar pedidos, contabilidad ni notificaciones. **El IPN Secret no se regenera ni modifica.** |
| **Puerta comercial** (orders.py) | En producción, `LIVE_ORDERS_ENABLED=true` exige HProxy live con clave y pasarela real: **los precios simulados no se venden nunca como reales** (`CommercialGateError`). Activar el gate con simulaciones avisa desde el panel. En desarrollo solo se avisa en log (la suite simula el ciclo completo con mocks por diseño). |
| **`.env.example`** | La regla entorno↔clave documentada justo donde se configura, con la explicación del 403 y el botón de verificación. |
| **`docs/lanzamiento-comercial.md`** (nuevo) | Requisitos pendientes para abrir operaciones reales (ver §5) + auditoría de controles con su prueba. |

## 3. Pruebas superadas (reales)

| Validación | Resultado |
| --- | --- |
| `pytest` (suite completa) | **132 passed, 1 skipped, 0 failed** (9.2 s) |
| Pruebas de v1.1.0 | **122/122 siguen pasando** (1 aserción adaptada: el aviso al activar el gate con simulaciones, comportamiento nuevo) |
| Pruebas nuevas (10) | 403 end-to-end, reintento tras fallo sin bloqueos, entorno por flag, aviso de `validate_runtime`, read-only sin efectos (OK y 403), botón admin de credenciales (sano y 403), mapeo 401/403 del cliente HTTP, IPN ajeno ignorado, puerta comercial en producción |
| `pyflakes app/` | **0 avisos** |
| Sin migraciones | Esquema intacto; `alembic upgrade head` sigue siendo no-op → `scripts/update.sh` compatible sin cambios |
| Coherencia de versión | `VERSION` = `pyproject.toml` = `app/__init__.py` = **1.1.1** |

La única prueba omitida sigue siendo la de migraciones contra **PostgreSQL 16
real** (requiere `TEST_POSTGRES_URL`; este entorno de auditoría no dispone de
PostgreSQL/Docker/root). Mitigada como en v1.1.0: regresión estática
equivalente sin PG + cero migraciones nuevas + `scripts/validate-pg.sh`
disponible en tu VPS tras el despliegue.

## 4. Limitaciones documentadas

1. **La corrección de tu `.env` la aplicas tú** (`NOWPAYMENTS_SANDBOX=false`):
   este trabajo no ha tocado tu `.env`, el IPN Secret, PostgreSQL, las claves
   de cifrado ni los volúmenes.
2. La prueba de credenciales verifica autenticación, no límites de la cuenta
   (p. ej. que la cuenta de NOWPayments tenga la cripto habilitada); eso se
   confirma con una compra real de prueba en sandbox o con la factura inicial.
3. Con «Elegir moneda al pagar» (auto), el importe mínimo lo aplica la
   pasarela al crear la factura; un rechazo por ese motivo cancela el pedido
   con el mensaje claro (regresión cubierta), pero el botón no lo anticipa.
4. `NOWPAYMENTS_SANDBOX` sigue por defecto en `true` en `.env.example` e
   `install.sh` (razonable para instalaciones nuevas de prueba); la trampa
   queda mitigada con el aviso de arranque, `validate_runtime`, el botón de
   solo lectura y esta documentación.

## 5. Requisitos pendientes para el lanzamiento comercial

Resumen ejecutivo (detalle completo en `docs/lanzamiento-comercial.md`):

1. Aplicar `NOWPAYMENTS_SANDBOX=false` y verificar con «Probar credenciales».
2. Aprobación de revendedor de HProxy vigente → `HPROXY_API_MODE=live` + clave.
3. Catálogo real sincronizado y productos habilitados con recargo revisado.
4. `PUBLIC_BASE_URL` en HTTPS con `NOWPAYMENTS_IPN_PATH_TOKEN` configurado.
5. Prueba completa de compra en sandbox (factura real de pruebas).
6. Solo entonces, activar `LIVE_ORDERS_ENABLED` (la puerta comercial bloquea
   la venta en producción si falta algo de lo anterior).
7. Durante toda la auditoría las operaciones reales permanecen **desactivadas**.

## 6. Archivos modificados

**Código**: `app/services/payments.py` (PaymentAuthError, verify_gateway_auth,
mapeo 401/403), `app/services/orders.py` (puerta comercial + CommercialGateError),
`app/bot/handlers/purchase.py` (aborto de pedidos y mensajes), `app/bot/handlers/admin_ops.py`
(probar credenciales + aviso de gate), `app/bot/texts.py`, `app/config.py`
(entorno + validate_runtime), `app/main.py` (log de arranque).

**Pruebas**: `tests/integration/test_np_auth_and_env.py` (nuevo, 10 pruebas),
`tests/integration/test_admin_panel_simulated.py` (aserción adaptada al aviso del gate).

**Docs/config**: `VERSION`, `app/__init__.py`, `pyproject.toml` (1.1.1),
`CHANGELOG.md`, `README.md`, `docs/manual-administrador.md`,
`docs/lanzamiento-comercial.md` (nuevo), `.env.example` (comentario entorno↔clave).

**Sin cambios**: `.env`, `NOWPAYMENTS_IPN_SECRET`, `alembic/`,
`scripts/update.sh`, `docker-compose.yml`, `Dockerfile`, `deploy/`.
