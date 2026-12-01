# Instalación — HacheProxy (HJ Proxy Store) v1.0.0 en VPS InterServer

Guía específica para: **Ubuntu 26.04.1 LTS (Resolute Raccoon) · 1 vCPU · 2 GB RAM · 40 GB disco**
Compatible también con Ubuntu 24.04 LTS (mismos pasos).

---

## 1. Compatibilidad verificada

| Componente | Estado | Detalle |
| --- | --- | --- |
| Ubuntu 26.04.1 LTS | ✅ Compatible | LTS publicada en abril de 2026; point release 26.04.1 (agosto 2026). El instalador la detecta y la declara soportada. |
| Docker Engine | ✅ Compatible | Docker Engine soporta oficialmente Ubuntu 26.04 (LTS) en su repositorio apt (`https://download.docker.com/linux/ubuntu`, codename `resolute`). El instalador añade fallback a `docker.io` de Ubuntu si el repo oficial aún no tuviera listas. |
| Docker Compose v2 | ✅ Compatible | Plugin oficial `docker-compose-plugin` (o `docker-compose-v2` de Ubuntu en el fallback). |
| PostgreSQL | ✅ Contenerizado | `postgres:16-alpine` dentro de Docker; la versión de PostgreSQL del host es **irrelevante** (no se instala nada de BD en el host). |
| Python | ✅ Contenerizado | `python:3.12-slim` en la imagen; el Python del host no se usa para producción. |
| Hardware (1 vCPU / 2 GB) | ✅ Suficiente | App monoproceso (uvicorn + aiogram + conciliador en un solo proceso) y PostgreSQL con `shared_buffers=128MB`. Límites de memoria por contenedor + swap de 2 GB protegen contra OOM. |
| Arquitectura | ✅ x86_64 (InterServer) | También aarch64 si algún día cambias de proveedor. |

Los secretos y la configuración viven en `.env` (permisos 600, excluido por `.gitignore`).
`LIVE_ORDERS_ENABLED=false` es forzado por el instalador: sin pedidos reales hasta activación manual.

---

## 2. Revisión de seguridad del procedimiento (previa a ejecutar)

| Amenaza / riesgo | Mitigación aplicada |
| --- | --- |
| Secretos visibles al escribirlos | El instalador usa `read -rs`: entrada oculta, sin eco en pantalla. |
| Secretos en el historial de la shell | Ningún secreto se pasa como argumento de comandos; todo va por entrada interactiva oculta. |
| Secretos impresos en logs o resumen | El resumen final solo muestra máscaras (`abcd…wxyz`); los logs del script no contienen valores. |
| `.env` publicado en GitHub | `.gitignore` excluye `.env` y `.env.*` (solo se publica `.env.example`); el instalador escribe con `umask 077` + `chmod 600`. |
| Fuga del PAT de GitHub en la VPS | **No se necesita token en la VPS**: el repo se clona por HTTPS público. El PAT solo se usa en tu máquina para push. |
| Activación accidental de operaciones reales | El instalador **fuerza** `LIVE_ORDERS_ENABLED=false` y revierte a `false` si lo encuenta en `true`. |
| BD expuesta a Internet | El contenedor `db` no publica puertos; solo la app publica en `127.0.0.1:8000` (tras Nginx con HTTPS). |
| Acceso a datos de clientes sin cifrar | `DATA_ENCRYPTION_KEY` (Fernet) se genera automáticamente y cifra las credenciales entregadas en reposo. |
| Webhook IPN falsificado | Firma HMAC-SHA512 oficial de NOWPayments + token aleatorio en la ruta del IPN (generado automáticamente). |
| Agotamiento de memoria (OOM) | Swap 2 GB (creado por el instalador si falta) + `mem_limit` por contenedor (app 512 MB, db 768 MB). |
| Instalador modificado en tránsito | Verifica que clonas el repo oficial; revisa `scripts/install.sh` antes de ejecutarlo (`less scripts/install.sh`). |

**Recomendación**: antes de ejecutarlo, revisa el instalador con `less scripts/install.sh` — es la práctica correcta con cualquier script de terceros, incluido el propio.

---

## 3. Instalación paso a paso (comandos en orden)

### Paso 0 — Conectarse y dejar el sistema al día

```bash
ssh root@TU_IP_VPS
apt update && apt upgrade -y
timedatectl set-timezone America/Lima   # o tu zona horaria
```

### Paso 1 — Firewall básico (opcional pero recomendado)

```bash
apt install -y ufw
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable
ufw status verbose
```

> El puerto 8000 NO se abre: la API interna solo escucha en `127.0.0.1`.

### Paso 2 — Clonar el repositorio existente (sin token, es público)

```bash
apt install -y git
mkdir -p /opt/hj-proxy-store
git clone https://github.com/HacheJotaDev/HacheProxy.git /opt/hj-proxy-store
cd /opt/hj-proxy-store
```

### Paso 3 — Revisar e instalar con el instalador interactivo

```bash
less scripts/install.sh            # revisa el script (buena práctica)
bash scripts/install.sh --selftest # valida los validadores internos (opcional)
bash scripts/install.sh            # instalación completa interactiva
```

El instalador hace, en orden:

1. **Preflight**: comprueba raíz/sudo, Ubuntu 24.04/26.04, arquitectura, RAM, disco (≥5 GB) y crea **swap de 2 GB** si falta (protección OOM en 2 GB RAM).
2. **Docker + Compose v2** desde el repositorio oficial de Docker (soporta Ubuntu 26.04) con fallback a `docker.io` de Ubuntu.
3. **Configuración interactiva** (secretos ocultos con `read -rs`):
   - `APP_ENV` (development por defecto)
   - `BOT_TOKEN` (oculto, validado con formato de BotFather)
   - `ADMIN_IDS` (tu ID numérico; valida dígitos)
   - `POSTGRES_PASSWORD` — **generada automáticamente** (28 caracteres; también puedes introducirla oculta)
   - `HPROXY_API_KEY` (oculta; Enter para dejar el **simulador** si aún no tienes aprobación de revendedor)
   - `NOWPAYMENTS_API_KEY` e `NOWPAYMENTS_IPN_SECRET` (ocultas; Enter para dejar el **simulador** de facturas)
   - `NOWPAYMENTS_SANDBOX` (por defecto `true`)
   - `PUBLIC_BASE_URL` (Enter si aún no tienes dominio: desde v1.6.9 la IP pública se detecta al arrancar y el IPN entra directo; la conciliación y la recuperación manual siguen como reserva)
   - `SUPPORT_USERNAME` y `MARKUP_PERCENT` (por defecto 100 → precio = costo × 2)
4. **Genera automáticamente** (nunca se preguntan ni se muestran): `NOWPAYMENTS_IPN_PATH_TOKEN`, `DATA_ENCRYPTION_KEY` (Fernet), `BOT_WEBHOOK_SECRET`.
5. **Fuerza `LIVE_ORDERS_ENABLED=false`** (y lo revierte si estuviera en `true`).
6. Escribe `.env` con `umask 077` y `chmod 600`, valida que no queden valores de plantilla, y solo entonces:
7. `docker compose build --pull` + `up -d` + espera el health check (máx. 120 s) + `docker compose ps`.
8. Imprime un resumen con **todos los secretos enmascarados**.

### Paso 4 — Verificar la instalación

```bash
cd /opt/hj-proxy-store
docker compose ps                        # ambos servicios "running/healthy"
curl http://127.0.0.1:8000/health        # ver abajo: estado POR COMPONENTE
docker compose logs --tail=30 app        # debe decir "Bot autenticado como @..." y "Bot en modo long polling"
docker stats --no-stream                 # consumo real de memoria
systemctl status docker --no-pager | head -5
```

Desde v1.0.2, `/health` informa el estado de cada componente; la verdad ya no
depende de que la API viva:

```json
{
  "status": "ok",
  "version": "1.0.2",
  "components": {
    "api": "ok",
    "database": "ok",
    "telegram": "running",
    "reconciler": "running"
  }
}
```

- `telegram`: `disabled` (sin BOT_TOKEN), `starting`, `running` (se autenticó
  contra Telegram y está en polling/webhook), `restarting` (fallo y reintento
  con backoff) o `failed` (caído). Con Telegram configurado y caído el estado
  global pasa a `degraded` y aparece `telegram_last_error` (sin secretos).
- Solo un fallo de PostgreSQL responde HTTP 503 (Docker marca el contenedor
  unhealthy); un fallo del bot responde 200 + `degraded` para no reiniciar el
  contenedor entero (la API y el IPN deben seguir vivos).

Arranque automático tras reinicios: `restart: unless-stopped` + Docker habilitado como servicio (`systemctl enable docker`).

### Paso 5 — HTTPS para webhooks (cuando tengas dominio)

```bash
apt install -y nginx certbot python3-certbot-nginx
cp deploy/nginx.conf /etc/nginx/sites-available/hj-proxy-store
nano /etc/nginx/sites-available/hj-proxy-store     # pon tu dominio
ln -sf /etc/nginx/sites-available/hj-proxy-store /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d tu-dominio.com                  # HTTPS automático
```

Luego en `.env`: `APP_ENV=production`, `PUBLIC_BASE_URL=https://tu-dominio.com` y `bash scripts/update.sh` (o `docker compose up -d`).
La URL del IPN que NOWPayments debe recibir es `PUBLIC_BASE_URL + /webhook/nowpayments + / + NOWPAYMENTS_IPN_PATH_TOKEN`; el bot la envía automáticamente al crear cada factura.

#### Sin dominio: callback IPN directo por IP pública (v1.6.9, modelo BotUlp)

Desde v1.6.9 el IPN ya no exige dominio ni Nginx: si `PUBLIC_BASE_URL` está
vacía, la IP pública de la VPS se detecta al arrancar (ipify, ifconfig.me,
ipinfo.io, checkip.amazonaws.com, icanhazip + socket de reserva) y cada factura
nace con el callback directo `http://IP_PUBLICA:8000/webhook/nowpayments[/token]`.
Para que NOWPayments alcance ese puerto (la restricción REAL en esta tienda):

```bash
# .env: publicar el puerto de la API a Internet (por defecto solo localhost)
API_PUBLISH_BIND=0.0.0.0
# firewall: permitir el puerto de la API
ufw allow 8000/tcp
bash scripts/update.sh
```

Restricciones REALES verificadas en la documentación oficial de NOWPayments
(HelpCenter «IPN and how to setup», colección Postman oficial): HTTPS **no** es
requisito del callback (`ipn_callback_url` admite http o https); lo que exige
es (1) URL pública — no localhost—, (2) endpoint sin autorización, (3) respuesta
≤3000 ms y (4) firewall sin bloqueo; si usas Cloudflare, permite sus IPs:
51.89.194.21 · 51.75.77.69 · 138.201.172.58 · 65.21.158.36. La autenticidad del
callback la garantiza la firma HMAC-SHA512 (IPN Secret) + el token de ruta;
HTTPS con dominio sigue siendo lo recomendado (cifra el cuerpo y es obligatorio
para el webhook de Telegram). Si la VPS está detrás de NAT 1:1, fija la IP a
mano con `AUTO_PUBLIC_IP`. Si NOWPayments rechazara la URL IPN de una factura
(HTTP 400/422), la factura se reintenta sin callback y el pago queda detectable
por conciliación o recuperación manual (auditoría `payment.ipn_callback_rejected`).

### Paso 6 — Reconfigurar sin reinstalar (opcional)

```bash
bash scripts/install.sh --gen-env-only   # solo re-pregunta la configuración y regenera .env
bash scripts/update.sh                   # recrea contenedores con la nueva config
```

Si `.env` ya existía, el instalador guarda copia `.env.bak-<fecha>` (también con permisos 600) antes de reescribirlo.

### Paso 7 — Backups diarios

```bash
crontab -e
# Añadir (backup diario 03:30, retención 14 días):
30 3 * * * cd /opt/hj-proxy-store && bash scripts/backup.sh >> /var/log/hj-backup.log 2>&1
```

- Actualizar código: `bash scripts/update.sh` (pull + build + migraciones + health).
- Restaurar: `bash scripts/restore.sh <archivo.sql.gz>` (pide confirmación explícita).

---

## 4. Consumo de memoria esperado (VPS 2 GB)

| Proceso | Memoría típica | Límite |
| --- | --- | --- |
| app (uvicorn + aiogram + conciliador, 1 proceso) | 120–200 MB | 512 MB (`mem_limit`) |
| postgres:16-alpine (shared_buffers 128 MB) | 150–250 MB | 768 MB (`mem_limit`) |
| Sistema + Docker | ~250–350 MB | — |
| Swap de reserva | 2 GB | creado por el instalador |

`MALLOC_ARENA_MAX=2` (Dockerfile) reduce la fragmentación de glibc en Python multi-hilo.

---

## 5. Pruebas locales con proveedores simulados

Las 50 pruebas usan **mocks de HProxy y NOWPayments** (sin dinero real, sin claves API).

### Opción A — Con Python del sistema o venv (Ubuntu 26.04 trae Python 3.13; también funciona 3.12)

```bash
cd /opt/hj-proxy-store
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest                      # 50 passed esperado
pytest tests/unit -q        # solo unitarias
deactivate
```

### Opción B — Todo dentro de Docker (recomendado en producción; no toca el host)

```bash
cd /opt/hj-proxy-store
docker compose run --rm --no-deps app sh -c \
  "pip install --quiet -r requirements-dev.txt && pytest -q"
```

### Ejecutar la app en modo simulado (sin Docker, para desarrollo)

```bash
cp .env.example .env        # claves vacías → modo mock automático
pip install -r requirements-dev.txt
python -m app.main          # API + bot (sin BOT_TOKEN: solo API) + conciliador
```

> Regla documentada: con claves vacías el sistema corre con **clientes simulados**; una integración
> real solo se declara operativa cuando `HPROXY_API_MODE=live` / claves NOWPayments presentes y
> pruebas de integración en sandbox pasadas (ver `docs/configuracion-apis.md`).

---

## 6. Activación a producción comercial (checklist — LIVE_ORDERS sigue en false)

1. Cuenta HProxy aprobada como revendedor y rate card activa.
2. `HPROXY_API_MODE=live` + clave de revendedor (edición manual de `.env`; el instalador no lo activa).
3. Claves NOWPayments de PRODUCCIÓN (`NOWPAYMENTS_SANDBOX=false`) + IPN secret + dominio con HTTPS.
4. Balance del revendedor con fondos y umbral de alerta configurado en el panel.
5. Catálogo sincronizado y productos habilitados desde el panel de administración.
6. Pruebas en sandbox end-to-end con montos pequeños verificadas.
7. Solo entonces: panel admin → Mantenimiento → Aprovisionamiento real **ON**.

## 7. Desarrollo local sin Docker (ya documentado antes)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env      # deja las claves vacías → modo mock
python -m app.main
pytest
```

## 8. Recuperación ante errores

Ver `docs/recuperacion-errores.md`: reinicio con pedidos pendientes, resultados inciertos de
aprovisionamiento, conciliación de pagos y restauración de backups.

---

## 9. Recuperación de una instalación v1.0.0 afectada por BUG-001/BUG-002 (v1.0.1)

Si tu VPS ya tiene Docker (incluso vía fallback `docker.io`), PostgreSQL, contenedores,
volumen `pgdata` y `.env`, NO reinstales: solo actualiza el código y reconstruye.

### Paso 1 — Crear config.local (opcional; evita re-teclear tus preferencias)

```bash
cd /opt/hj-proxy-store
cat > config.local <<'EOF'
APP_ENV=development
ADMIN_IDS=TU_ID_DE_TELEGRAM
SUPPORT_USERNAME=TU_USUARIO_DE_SOPORTE
PUBLIC_BASE_URL=
MARKUP_PERCENT=100
EOF
chmod 600 config.local
```

`config.local` está en `.gitignore` (no se publica) y `scripts/install.sh` lo usa
automáticamente en cada instalación o reconfiguración. Los SECRETOS no van aquí: siguen en
`.env`, que el instalador conserva (y si reconfiguras, guarda antes copia `.env.bak-*`).

### Paso 2 — Actualizar código y reconstruir (preserva .env y datos)

```bash
cd /opt/hj-proxy-store
git pull
bash scripts/update.sh       # pull ya hecho → build + alembic upgrade head (corregida) + up -d + health
curl http://127.0.0.1:8000/health
```

Qué preserva y qué no:

| Elemento | ¿Se conserva? | Nota |
| --- | --- | --- |
| `.env` (secretos, ADMIN_IDS, LIVE_ORDERS_ENABLED=false) | ✅ | `update.sh` no lo toca |
| Volumen `pgdata` (todos los datos) | ✅ | los contenedores se recrean, el volumen no |
| Contraseñas/claves generadas | ✅ | sin regeneración |
| Esquema BD | ✅ | la migración 0001 corregida se aplica limpiamente: el fallo de v1.0.0 hizo rollback transaccional total (0 tablas, sin `alembic_version`), así que `upgrade head` crea el esquema completo sin conflictos |

Si `update.sh` reportara `git pull` conflictivo por cambios locales (p. ej. editaste
`.env.example`), guarda tus cambios: `git stash && git pull && git stash pop`.

### Paso 3 — (Opcional) Cambiar del fallback docker.io al repositorio oficial de Docker

Tu VPS quedó con `docker.io` de Ubuntu, que funciona correctamente. Si prefieres el
repositorio oficial (Docker CE + Compose plugin oficial), con la clave GPG bien instalada:

```bash
sudo rm -f /etc/apt/keyrings/docker.gpg /etc/apt/keyrings/docker.asc
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /tmp/docker.asc
sudo install -m 0644 /tmp/docker.asc /etc/apt/keyrings/docker.asc && rm -f /tmp/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources > /dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt-get update && sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
```

Causa técnica de BUG-002 (v1.0.0): el instalador ejecuta `umask 077` y creaba
`docker.gpg` con permisos 600 → el usuario de sandbox de apt (`_apt`/gpgv) no podía leer la
clave → `NO_PUBKEY 7EA0A9C3F273FCD8` (esa subclave SÍ está en la clave oficial; era solo
ilegible). La corrección instala `docker.asc` con `install -m 0644` (inmune al umask) y
**no desactiva la verificación de firmas** en ningún caso.

### Paso 4 — Verificar el arreglo sobre PostgreSQL real

```bash
bash scripts/validate-pg.sh --docker   # levanta postgres:16-alpine efímero, corre migraciones y health
```

Espera: `VALIDACIÓN POSTGRESQL COMPLETADA (migraciones + esquema + arranque + health)`.
El contenedor de validación se elimina solo; no toca tu volumen `pgdata`.

## 10. Comprobaciones finales tras actualizar

```bash
docker compose ps
docker compose exec app python -c "from app import __version__; print(__version__)"   # 1.0.2
curl http://127.0.0.1:8000/health          # "version":"1.0.2" + components (telegram: running)
grep '^LIVE_ORDERS_ENABLED=' .env          # false
```

### Notas de la v1.0.2

- **BUG-003**: causa raíz fue un `NameError` (variable `logger` no definida en
  `run_bot()`) que mataba la tarea del bot en silencio; ahora existe
  supervisión de tareas (`app/services/supervisor.py`) con reintentos con
  backoff y registro con redacción de secretos. Si ves `Tarea crítica 'bot'
  falló…` en los logs, el motivo real del fallo aparecerá en ese ERROR.
- **BUG-005**: `scripts/update.sh` ahora espera hasta 120 s y distingue
  "iniciándose" de "fallo definitivo"; sale 0 si todo OK, 2 si el servicio está
  arriba pero degradado (mira los componentes impresos), 1 si hay fallo
  definitivo (imprime `docker compose ps` y los últimos logs).
