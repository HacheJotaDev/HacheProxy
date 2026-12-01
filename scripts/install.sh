#!/usr/bin/env bash
# ============================================================
# HJ Proxy Store v1.0.0 — Instalador interactivo seguro
# Objetivo: VPS Ubuntu Server 24.04 / 26.04 LTS
#           (probado para InterServer: 1 vCPU, 2 GB RAM, 40 GB)
#
# Garantías de seguridad del procedimiento:
#   1. Los secretos se escriben con `read -rs` (entrada oculta, sin eco
#      y sin aparecer en argumentos de comandos ni en el historial).
#   2. .env se crea con umask 077 y chmod 600; .gitignore excluye .env*.
#   3. Ningún secreto se imprime en pantalla (resumen solo con máscara).
#   4. El instalador FUERZA LIVE_ORDERS_ENABLED=false: nunca activa
#      operaciones reales (requiere aprobación comercial + pruebas).
#   5. El token de GitHub NO se necesita en la VPS (clonación pública).
#   6. Claves automáticas: POSTGRES_PASSWORD, NOWPAYMENTS_IPN_PATH_TOKEN,
#      DATA_ENCRYPTION_KEY (Fernet) y BOT_WEBHOOK_SECRET.
#
# Uso:  bash scripts/install.sh            # instalación interactiva
#       bash scripts/install.sh --selftest # prueba de validadores (sin efectos)
# ============================================================
set -euo pipefail
umask 077

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$APP_DIR"
ENV_FILE="$APP_DIR/.env"

log()  { echo ">> $*"; }
warn() { echo "!! $*" >&2; }
die()  { echo "XX $*" >&2; exit 1; }

# ---- Configuración local reutilizable (v1.0.1: no re-teclear preferencias) ----
# Archivo config.local (gitignored, chmod 600) con pares KEY=VALUE:
#   APP_ENV, ADMIN_IDS, SUPPORT_USERNAME, PUBLIC_BASE_URL, MARKUP_PERCENT
# Los SECRETOS (tokens/claves) NO van aquí: siguen en .env, que el instalador conserva.
LOCAL_CFG="$APP_DIR/config.local"
LOCAL_APP_ENV=""; LOCAL_ADMIN_IDS=""; LOCAL_SUPPORT_USERNAME=""; LOCAL_PUBLIC_BASE_URL=""; LOCAL_MARKUP_PERCENT=""
if [ -f "$LOCAL_CFG" ]; then
    # shellcheck disable=SC1090
    . "$LOCAL_CFG"
    LOCAL_APP_ENV="${APP_ENV:-}"; LOCAL_ADMIN_IDS="${ADMIN_IDS:-}"; LOCAL_SUPPORT_USERNAME="${SUPPORT_USERNAME:-}"
    LOCAL_PUBLIC_BASE_URL="${PUBLIC_BASE_URL:-}"; LOCAL_MARKUP_PERCENT="${MARKUP_PERCENT:-}"
    unset APP_ENV ADMIN_IDS SUPPORT_USERNAME PUBLIC_BASE_URL MARKUP_PERCENT
    chmod 600 "$LOCAL_CFG" 2>/dev/null || true
    log "Preferencias locales cargadas desde config.local (archivo privado, no se publica)."
fi

# Toma el valor de config.local si existe y es válido; si no, pregunta (con default)
use_local_or_prompt() { # $1=variable-destino $2=valor-local $3=validador $4=etiqueta $5=prompt $6=error $7=default $8=req(yes/no)
    local dest="$1" val="$2" validator="$3" label="$4" msg="$5" err="$6" def="${7:-}" req="${8:-yes}"
    if [ -n "$val" ]; then
        if [ -z "$validator" ] || "$validator" "$val"; then
            printf -v "$dest" '%s' "$val"
            log "$label tomado de config.local."
            return 0
        fi
        warn "$label de config.local es inválido; se pregunta de nuevo."
    fi
    printf -v "$dest" '%s' "$(prompt_visible "$msg" "$req" "${validator:-}" "$err" "$def")"
}

# ---------- Utilidades ----------

# Enmaresta un secreto para el resumen (nunca lo muestra completo)
mask() {
    local s="${1:-}"
    if [ -z "$s" ]; then echo "(vacío)"; return; fi
    if [ "${#s}" -le 8 ]; then echo "****"; else echo "${s:0:4}…${s: -4}"; fi
}

rand_str() { # cadena alfanumérica aleatoria de N caracteres (URL-safe, sin SIGPIPE)
    local n="$1" raw
    raw="$(head -c 128 /dev/urandom | tr -dc 'A-Za-z0-9')"
    while [ "${#raw}" -lt "$n" ]; do
        raw="$raw$(head -c 64 /dev/urandom | tr -dc 'A-Za-z0-9')"
    done
    printf '%s' "${raw:0:$n}"
}

fernet_key() { # clave Fernet válida: urlsafe_b64 de 32 bytes
    if command -v python3 >/dev/null 2>&1; then
        python3 -c "import base64,secrets;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
    else
        openssl rand -base64 32 | tr '/+' '_-'
    fi
}

# ---------- Validadores (usados también por --selftest) ----------

is_bot_token()   { [[ "${1:-}" =~ ^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$ ]]; }
is_admin_ids()   {
    local raw="${1:-}" p
    [[ "$raw" =~ ^[0-9]+(,[0-9]+)*$ ]] || return 1
    local IFS=','
    for p in $raw; do
        [ "${#p}" -ge 3 ] && [ "${#p}" -le 20 ] || return 1
    done
    return 0
}
is_markup()      {
    [[ "${1:-}" =~ ^[0-9]+([.][0-9]+)?$ ]] || return 1
    awk -v v="$1" 'BEGIN{exit !(v>=0 && v<=1000)}'
}
is_https_url()   { [[ "${1:-}" =~ ^https://[A-Za-z0-9.-]+([:][0-9]+)?/?$ ]]; }
is_any_url()    { is_https_url "$1" || [[ "${1:-}" =~ ^http://[A-Za-z0-9.-]+([:][0-9]+)?/?$ ]]; }
is_pg_password() { [ "${#1}" -ge 12 ] && [[ "$1" =~ ^[A-Za-z0-9_-]+$ ]]; }

# ---------- Entrada de secretos (oculta) ----------

prompt_secret() { # $1=nombre (para aviso) $2=prompt $3=obligatorio(yes/no) $4=validador $5=mensaje de error
    local name="$1" msg="$2" req="${3:-yes}" validator="${4:-}" errmsg="${5:-}"
    local val=""
    while :; do
        printf '%s' "$msg" >&2
        read -rs val
        echo >&2
        if [ -z "$val" ] && [ "$req" = "no" ]; then break; fi
        if [ -z "$val" ]; then warn "Valor requerido; inténtalo de nuevo."; continue; fi
        if [ -n "$validator" ] && ! "$validator" "$val"; then
            warn "$errmsg"; continue
        fi
        break
    done
    printf '%s' "$val"
}

prompt_visible() { # $1=prompt $2=obligatorio $3=validador $4=error $5=por defecto
    local msg="$1" req="${2:-yes}" validator="${3:-}" errmsg="${4:-}" def="${5:-}"
    local val=""
    while :; do
        local shown="$msg"
        [ -n "$def" ] && shown="$msg [$def]"
        printf '%s' "$shown: " >&2
        read -r val
        [ -z "$val" ] && val="$def"
        if [ -z "$val" ] && [ "$req" = "no" ]; then break; fi
        if [ -z "$val" ]; then warn "Valor requerido; inténtalo de nuevo."; continue; fi
        if [ -n "$validator" ] && ! "$validator" "$val"; then warn "$errmsg"; continue; fi
        break
    done
    printf '%s' "$val"
}

confirm() { # $1=pregunta $2=por defecto (y/n) → devuelve 0 si sí
    local ans=""
    printf '%s [%s] ' "$1" "${2:-n}"
    read -r ans
    ans="${ans:-${2:-n}}"
    [[ "$ans" =~ ^[sSííYy1] ]] || [[ "$ans" == "si" ]] || [[ "$ans" == "SI" ]]
}

# ---------- Prueba de validadores (sin efectos en el sistema) ----------

if [ "${1:-}" = "--selftest" ]; then
    fail=0
    check() { # $1=desc $2=resultado(0 ok)
        if [ "$2" -eq 0 ]; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi
    }
    check_neg() { # $1=desc $2=resultado(se espera != 0)
        if [ "$2" -ne 0 ]; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi
    }
    check "bot_token válido"      "$(is_bot_token '123456789:AAExampleTokenValue_1234567890abcdef'; echo $?)"
    check_neg "bot_token inválido"    "$(is_bot_token 'no-es-un-token'; echo $?)"
    check "admin_ids válido"      "$(is_admin_ids '111222333,444555666'; echo $?)"
    check_neg "admin_ids inválido"    "$(is_admin_ids 'abc'; echo $?)"
    check "markup 100 válido"     "$(is_markup '100'; echo $?)"
    check_neg "markup 5000 inválido"  "$(is_markup '5000'; echo $?)"
    check "URL https válida"      "$(is_https_url 'https://midominio.com'; echo $?)"
    check_neg "URL http rechazada"    "$(is_https_url 'http://midominio.com'; echo $?)"
    k="$(fernet_key)"
    check "clave Fernet generada" "$(echo "$k" | python3 -c 'import sys;from cryptography.fernet import Fernet;Fernet(sys.stdin.read().strip().encode())' >/dev/null 2>&1; echo $?)"
    [ "$(rand_str 24 | wc -c)" -eq 24 ] && r=0 || r=1
    check "rand_str 24 chars"     "$r"
    check_neg "pg_password corta"     "$(is_pg_password 'abc123'; echo $?)"
    check "pg_password válida"    "$(is_pg_password 'ClaveSegura2026xY'; echo $?)"
    echo "SELFTEST=$([ "$fail" -eq 0 ] && echo OK || echo FAIL)"
    exit "$fail"
fi

# ============================================================
# 1) Preflight del sistema
# ============================================================
log "HJ Proxy Store: instalador interactivo"
log "Directorio: $APP_DIR"

if [ "${1:-}" = "--gen-env-only" ]; then
    GEN_ENV_ONLY=1
    log "Modo --gen-env-only: solo configuración interactiva de .env (sin Docker)."
else
    GEN_ENV_ONLY=0
fi

if [ -t 0 ]; then :; else die "Este instalador necesita una terminal interactiva (SSH a la VPS)."; fi

if [ "$GEN_ENV_ONLY" -eq 0 ]; then
SUDO=""
if [ "$(id -u)" -eq 0 ]; then SUDO=""; elif command -v sudo >/dev/null 2>&1; then SUDO="sudo"; else die "Ejecuta como root o con sudo disponible."; fi

. /etc/os-release
if [ "${ID:-}" != "ubuntu" ]; then warn "Distribución no-Ubuntu (${ID:-?}): continúa bajo tu responsabilidad."; fi
case "${VERSION_ID:-}" in
    24.04*|26.04*) log "Ubuntu ${VERSION_ID} LTS detectada: compatible." ;;
    *) warn "Ubuntu ${VERSION_ID:-desconocida}: no probada oficialmente (24.04/26.04 LTS son las soportadas).";;
esac
case "$(uname -m)" in
    x86_64|aarch64) log "Arquitectura $(uname -m): compatible." ;;
    *) die "Arquitectura no soportada: $(uname -m)";;
esac

RAM_MB="$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)"
[ "$RAM_MB" -ge 1500 ] || warn "RAM ${RAM_MB} MB por debajo de 1500 MB: se aplicarán límites de memoria y swap."
DISK_GB="$(df -BG "$APP_DIR" | awk 'NR==2{gsub("G","",$4);print int($4)}')"
[ "$DISK_GB" -ge 5 ] || die "Solo quedan ${DISK_GB} GB de disco: se necesitan al menos 5 GB."

# --- Swap (protección OOM en VPS de 2 GB) ---
SWAP_MB="$(awk '/SwapTotal/{print int($2/1024)}' /proc/meminfo)"
if [ "${SWAP_MB:-0}" -lt 1500 ] && [ ! -f /swapfile ]; then
    if confirm "Swap insuficiente (${SWAP_MB:-0} MB). ¿Crear /swapfile de 2 GB?" "y"; then
        log "Creando swap 2G…"
        $SUDO fallocate -l 2G /swapfile && $SUDO chmod 600 /swapfile
        $SUDO mkswap /swapfile >/dev/null && $SUDO swapon /swapfile
        grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | $SUDO tee -a /etc/fstab >/dev/null
        log "Swap activada: $(awk '/SwapTotal/{print int($2/1024)" MB"}' /proc/meminfo)"
    fi
fi
fi  # fin preflight ($GEN_ENV_ONLY=1 lo omite)

# ============================================================
# 2) Docker + Compose (repositorio oficial; soporta Ubuntu 26.04)
# ============================================================
DOCKER=(docker)
if [ "$GEN_ENV_ONLY" -eq 0 ]; then
need_docker=1
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then need_docker=0; DOCKER=(docker)
elif command -v docker >/dev/null 2>&1 && $SUDO docker info >/dev/null 2>&1; then need_docker=0; DOCKER=($SUDO docker)
fi

if [ "$need_docker" -eq 1 ]; then
    log "Instalando Docker Engine + Compose (repositorio oficial)…"
    $SUDO apt-get update -y -qq
    $SUDO apt-get install -y -qq ca-certificates curl gnupg
    $SUDO install -m 0755 -d /etc/apt/keyrings
    # BUG-002 (v1.0.1): clave GPG según doc oficial de Docker — formato .asc con
    # chmod a+r (inmune al umask 077 del instalador, que dejaba docker.gpg con 600
    # y gpgv de apt no podía leerla → NO_PUBKEY). Se elimina cualquier rest���os
    # de intentos previos (.gpg) sin debilitar la verificación criptográfica.
    $SUDO rm -f /etc/apt/keyrings/docker.gpg /etc/apt/keyrings/docker.asc
    TMP_KEY="$(mktemp)"
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$TMP_KEY" \
        || die "No se pudo descargar la clave GPG oficial de Docker."
    $SUDO install -m 0644 "$TMP_KEY" /etc/apt/keyrings/docker.asc
    rm -f "$TMP_KEY"
    # Repositorio oficial en formato deb822 (.sources) con Signed-By explícito:
    # la verificación de firmas apt queda SIEMPRE activa.
    $SUDO tee /etc/apt/sources.list.d/docker.sources > /dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "\${UBUNTU_CODENAME:-\$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
    if ! $SUDO apt-get update -y -qq; then
        warn "El repositorio oficial aún no tiene listas para el codename de esta Ubuntu; uso docker.io de Ubuntu."
        $SUDO rm -f /etc/apt/sources.list.d/docker.sources /etc/apt/sources.list.d/docker.list
        $SUDO apt-get update -y -qq
        $SUDO apt-get install -y -qq docker.io docker-compose-v2 || $SUDO apt-get install -y -qq docker.io docker-compose-plugin
    else
        $SUDO apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    fi
    $SUDO systemctl enable --now docker >/dev/null 2>&1 || true
    if docker info >/dev/null 2>&1; then DOCKER=(docker)
    elif $SUDO docker info >/dev/null 2>&1; then DOCKER=($SUDO docker)
    else die "Docker instalado pero no responde; revisa 'systemctl status docker'."; fi
    log "Docker $(docker --version | awk '{print $3}' | tr -d ',') listo."
fi
docker compose version >/dev/null 2>&1 || "${DOCKER[@]}" compose version >/dev/null 2>&1 || die "Falta el plugin Compose v2."
fi  # fin docker ($GEN_ENV_ONLY=1 lo omite)

# ============================================================
# 3) Configuración interactiva (secretos ocultos)
# ============================================================
if [ -f "$ENV_FILE" ]; then
    if confirm "Ya existe .env. ¿Reconfigurarlo? (se guarda copia .env.bak-*)" "n"; then
        BAK=".env.bak-$(date +%Y%m%d%H%M%S)"
        cp "$ENV_FILE" "$BAK" && chmod 600 "$BAK" && log "Backup: $BAK"
    else
        log "Configuración conservada. Solo se completarán claves automáticas que falten."
        CONFIGURE=0
    fi
else
    CONFIGURE=1
fi

if [ "${CONFIGURE:-0}" -eq 1 ]; then
    echo
    echo "=== Configuración de HJ Proxy Store ==="
    echo "(los secretos no se muestran al escribirlos; nada se imprime en pantalla)"
    echo
    use_local_or_prompt APP_ENV "$LOCAL_APP_ENV" "" "APP_ENV" \
        "Entorno [development=pruebas / production= HTTPS+reglas estrictas]" "" "development" "yes"
    if [ "$APP_ENV" != "development" ] && [ "$APP_ENV" != "production" ] && [ "$APP_ENV" != "staging" ]; then die "APP_ENV inválido"; fi

    while :; do
        BOT_TOKEN="$(prompt_secret "BOT_TOKEN" "BOT_TOKEN (de @BotFather, entrada oculta): " yes is_bot_token "Formato inválido (esperado 123456:AA…). Copia el token completo.")"
        [ -n "$BOT_TOKEN" ] && break
    done

    use_local_or_prompt ADMIN_IDS "$LOCAL_ADMIN_IDS" is_admin_ids "ADMIN_IDS" \
        "ADMIN_IDS (tu ID numérico de Telegram; varios separados por coma)" \
        "Solo dígitos separados por coma (ej. 111222333,444555666)" "" "yes"

    echo
    echo "-- Base de datos PostgreSQL --"
    if confirm "¿Generar POSTGRES_PASSWORD fuerte automáticamente? (recomendado)" "y"; then
        POSTGRES_PASSWORD="$(rand_str 28)"
    else
        POSTGRES_PASSWORD="$(prompt_secret "POSTGRES_PASSWORD" "POSTGRES_PASSWORD (oculta, >=12, solo A-Za-z0-9): " yes is_pg_password "Mínimo 12 caracteres, solo letras y números.")"
    fi

    echo
    echo "-- Proveedor HProxy (revendedor) --"
    HPROXY_API_KEY="$(prompt_secret "HPROXY_API_KEY" "HPROXY_API_KEY (oculta; Enter si aún NO tienes aprobación → simulador): " no "" "")"
    HPROXY_API_MODE="mock"
    if [ -n "$HPROXY_API_KEY" ]; then
        if confirm "¿Usar HProxy REAL (live)? Requiere cuenta de revendedor aprobada por HProxy." "n"; then
            HPROXY_API_MODE="live"
        fi
    fi

    echo
    echo "-- Pagos NOWPayments --"
    NOWPAYMENTS_API_KEY="$(prompt_secret "NOWPAYMENTS_API_KEY" "NOWPAYMENTS_API_KEY (oculta; Enter si aún no la tienes → facturas simuladas): " no "" "")"
    NOWPAYMENTS_IPN_SECRET="$(prompt_secret "NOWPAYMENTS_IPN_SECRET" "NOWPAYMENTS_IPN_SECRET (oculta; se muestra una vez en el panel de NOWPayments): " no "" "")"
    NOWPAYMENTS_SANDBOX="true"
    if [ -n "$NOWPAYMENTS_API_KEY" ]; then
        confirm "¿Usar NOWPayments SANDBOX (pruebas sin dinero real)? Recomendado: sí." "y" && NOWPAYMENTS_SANDBOX="true" || NOWPAYMENTS_SANDBOX="false"
        if [ "$NOWPAYMENTS_SANDBOX" = "false" ]; then
            warn "NOWPayments PRODUCCIÓN: verificará cobros reales una vez actives LIVE_ORDERS. Sigue con cuidado."
        fi
    fi

    echo
    echo "-- URLs y contacto --"
    _url_validator="is_any_url"
    if [ "$APP_ENV" = "production" ]; then _url_validator="is_https_url"; fi
    if [ -n "$LOCAL_PUBLIC_BASE_URL" ]; then
        if { [ "$APP_ENV" = "production" ] && is_https_url "$LOCAL_PUBLIC_BASE_URL"; } || { [ "$APP_ENV" != "production" ] && is_any_url "$LOCAL_PUBLIC_BASE_URL"; }; then
            PUBLIC_BASE_URL="$LOCAL_PUBLIC_BASE_URL"
            log "PUBLIC_BASE_URL tomado de config.local."
        else
            warn "PUBLIC_BASE_URL de config.local no válido para APP_ENV=$APP_ENV; se pregunta."
            PUBLIC_BASE_URL="$(prompt_visible "PUBLIC_BASE_URL (https://tu-dominio.com; Enter si aún no tienes dominio → IPN directo con la IP pública detectada (v1.6.9))" no "$_url_validator" "URL inválida (https:// obligatorio en producción).")"
        fi
    else
        PUBLIC_BASE_URL="$(prompt_visible "PUBLIC_BASE_URL (https://tu-dominio.com; Enter si aún no tienes dominio → IPN directo con la IP pública detectada (v1.6.9))" no "$_url_validator" "URL inválida (https:// obligatorio en producción).")"
    fi
    use_local_or_prompt SUPPORT_USERNAME "$LOCAL_SUPPORT_USERNAME" "" "SUPPORT_USERNAME" \
        "Usuario de Telegram de soporte (sin @; opcional)" "" "" "no"
    use_local_or_prompt MARKUP_PERCENT "$LOCAL_MARKUP_PERCENT" is_markup "MARKUP_PERCENT" \
        "MARKUP_PERCENT: recargo sobre el costo del proveedor (ej. 100 → precio = costo × 2)" \
        "Número entre 0 y 1000" "100" "yes"

    echo
    echo "-- Seguridad de operaciones --"
    echo "LIVE_ORDERS_ENABLED se establece en FALSE (obligatorio en esta instalación)."
    echo "Ningún pedido real se aprovisionará hasta que TÚ lo actives manualmente, tras:"
    echo "  1) aprobación comercial de HProxy, 2) pruebas de integración en sandbox,"
    echo "  3) decisión expresa tuya (editando .env). El instalador no puede activarlo."

    # ---- Claves automáticas (nunca se preguntan ni se muestran) ----
    NOWPAYMENTS_IPN_PATH_TOKEN="$(rand_str 24)"
    DATA_ENCRYPTION_KEY="$(fernet_key)"
    BOT_WEBHOOK_SECRET="$(rand_str 48)"

    # ---- Escritura segura de .env ----
    TMP_ENV="$APP_DIR/.env.tmp.$$"
    cat > "$TMP_ENV" <<EOF
# HJ Proxy Store v1.0.0 — generado por scripts/install.sh el $(date -u +%Y-%m-%dT%H:%M:%SZ)
# Permisos 600. NUNCA subas este archivo a git (.gitignore ya lo excluye).

APP_ENV=${APP_ENV}
LOG_LEVEL=INFO

BOT_TOKEN=${BOT_TOKEN}
ADMIN_IDS=${ADMIN_IDS}

POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
DATABASE_URL=postgresql+asyncpg://hjstore:${POSTGRES_PASSWORD}@db:5432/hjproxy

HPROXY_API_KEY=${HPROXY_API_KEY}
HPROXY_API_MODE=${HPROXY_API_MODE}
HPROXY_API_BASE_URL=https://hproxy.com/api/v1

NOWPAYMENTS_API_KEY=${NOWPAYMENTS_API_KEY}
NOWPAYMENTS_IPN_SECRET=${NOWPAYMENTS_IPN_SECRET}
NOWPAYMENTS_SANDBOX=${NOWPAYMENTS_SANDBOX}

PUBLIC_BASE_URL=${PUBLIC_BASE_URL}

MARKUP_PERCENT=${MARKUP_PERCENT}
LIVE_ORDERS_ENABLED=false
PRICE_DRIFT_TOLERANCE_PERCENT=0
PAYMENT_EXPIRY_HOURS=24

RECONCILE_INTERVAL_MINUTES=10
CATALOG_SYNC_HOURS=12
RATE_LIMIT_PER_MINUTE=30
MAX_OPEN_ORDERS_PER_USER=3
MAX_ORDER_AMOUNT_CENTS=50000
DAILY_PURCHASE_LIMIT_CENTS=100000

API_HOST=0.0.0.0
API_PORT=8000
NOWPAYMENTS_IPN_PATH_TOKEN=${NOWPAYMENTS_IPN_PATH_TOKEN}
BOT_WEBHOOK_ENABLED=false
BOT_WEBHOOK_PATH=/webhook/telegram
BOT_WEBHOOK_SECRET=${BOT_WEBHOOK_SECRET}

DATA_ENCRYPTION_KEY=${DATA_ENCRYPTION_KEY}

SUPPORT_USERNAME=${SUPPORT_USERNAME}
EOF
    mv "$TMP_ENV" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    log ".env escrito con permisos 600 ($(stat -c '%a' "$ENV_FILE"))."

    if grep -qE '^(BOT_TOKEN|POSTGRES_PASSWORD)=()$' "$ENV_FILE" || grep -q 'CAMBIA_ESTA_CLAVE' "$ENV_FILE"; then
        die "Validación de .env fallida: hay valores vacíos o de plantilla. Revisa la instalación."
    fi
fi

# ---- Completar claves automáticas faltantes (instalaciones previas) ----
grep -q '^NOWPAYMENTS_IPN_PATH_TOKEN=..*' "$ENV_FILE" || { printf '\nNOWPAYMENTS_IPN_PATH_TOKEN=%s\n' "$(rand_str 24)" >> "$ENV_FILE"; chmod 600 "$ENV_FILE"; log "IPN_PATH_TOKEN generado."; }
grep -q '^DATA_ENCRYPTION_KEY=..*'    "$ENV_FILE" || { printf '\nDATA_ENCRYPTION_KEY=%s\n'    "$(fernet_key)"    >> "$ENV_FILE"; chmod 600 "$ENV_FILE"; log "DATA_ENCRYPTION_KEY generada."; }
grep -q '^BOT_WEBHOOK_SECRET=..*'     "$ENV_FILE" || { printf '\nBOT_WEBHOOK_SECRET=%s\n'    "$(rand_str 48)"    >> "$ENV_FILE"; chmod 600 "$ENV_FILE"; log "BOT_WEBHOOK_SECRET generado."; }
grep -q '^POSTGRES_PASSWORD=..*'      "$ENV_FILE" || { printf '\nPOSTGRES_PASSWORD=%s\n'     "$(rand_str 28)"   >> "$ENV_FILE"; chmod 600 "$ENV_FILE"; log "POSTGRES_PASSWORD generada."; }

# ---- Salvaguarda comercial: jamás activar operaciones reales ----
if grep -q '^LIVE_ORDERS_ENABLED=true' "$ENV_FILE"; then
    sed -i 's/^LIVE_ORDERS_ENABLED=true/LIVE_ORDERS_ENABLED=false/' "$ENV_FILE"
    warn "LIVE_ORDERS_ENABLED estaba en true y fue DEVUELTO a false por seguridad."
fi

# ============================================================
# 4) Construcción y arranque (se omite en --gen-env-only)
# ============================================================
if [ "$GEN_ENV_ONLY" -eq 1 ]; then
    log "--gen-env-only: .env listo en $ENV_FILE (permiso $(stat -c '%a' "$ENV_FILE")). Fin."
    exit 0
fi
log "Construyendo imagen (puede tardar 2-5 min)…"
"${DOCKER[@]}" compose build --pull 2>&1 | tail -3 || die "Fallo el build; revisa la salida con: ${DOCKER[*]} compose build"
log "Arrancando servicios…"
"${DOCKER[@]}" compose up -d || die "Fallo al arrancar; revisa: ${DOCKER[*]} compose logs"

log "Esperando health check (máx 120 s)…"
ok=""
for i in $(seq 1 40); do
    if curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then ok=1; break; fi
    sleep 3
done
[ -n "$ok" ] || { warn "La API no responde aún."; "${DOCKER[@]}" compose logs --tail=40 app; die "Revisa los logs y vuelve a ejecutar el instalador."; }

"${DOCKER[@]}" compose ps
echo
log "INSTALACIÓN COMPLETADA"
echo
echo "Resumen (secretos enmascarados):"
echo "  APP_ENV            = $(grep '^APP_ENV=' "$ENV_FILE" | cut -d= -f2)"
echo "  BOT_TOKEN          = $(mask "$(sed -n 's/^BOT_TOKEN=//p' "$ENV_FILE")")"
echo "  ADMIN_IDS          = $(grep '^ADMIN_IDS=' "$ENV_FILE" | cut -d= -f2)"
echo "  POSTGRES_PASSWORD  = $(mask "$(sed -n 's/^POSTGRES_PASSWORD=//p' "$ENV_FILE")")"
echo "  HPROXY_API_MODE    = $(grep '^HPROXY_API_MODE=' "$ENV_FILE" | cut -d= -f2)"
echo "  NOWPAYMENTS_SANDBOX= $(grep '^NOWPAYMENTS_SANDBOX=' "$ENV_FILE" | cut -d= -f2)"
echo "  PUBLIC_BASE_URL    = $(sed -n 's/^PUBLIC_BASE_URL=//p' "$ENV_FILE")"
echo "  LIVE_ORDERS_ENABLED= $(grep '^LIVE_ORDERS_ENABLED=' "$ENV_FILE" | cut -d= -f2)"
echo
echo "Siguientes pasos:"
echo "  1) Abre tu bot en Telegram y envía /start (modo simulado mientras haya mocks)."
echo "  2) HTTPS para webhooks: ver docs/instalacion.md §5 (nginx + certbot)."
echo "  3) Backup diario: docs/instalacion.md §7 (cron + scripts/backup.sh)."
echo "  4) Pruebas con proveedores simulados: pytest (docs/instalacion.md §8)."
echo "  5) Producción real: solo tras aprobación de HProxy y pruebas en sandbox."
