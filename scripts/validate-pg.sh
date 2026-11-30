#!/usr/bin/env bash
# ============================================================
# HJ Proxy Store v1.0.1 — Validación de integración con PostgreSQL REAL
#
# Guarda de regresión BUG-001: ejecuta las migraciones Alembic desde una BD
# VACÍA sobre PostgreSQL 16 real, verifica el esquema y el health check de la
# app. Las pruebas estándar (SQLite) NO detectaban este tipo de error.
#
# Uso:
#   bash scripts/validate-pg.sh --docker   # levanta postgres:16-alpine efímero (VPS)
#   bash scripts/validate-pg.sh --host     # usa un PostgreSQL ya en marcha
#                                          # (PGHOST, PGPORT, PGUSER, PGPASSWORD)
# ============================================================
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

MODE="${1:---docker}"
PORT="${PG_VALIDATE_PORT:-55432}"
PASS="hjvalidatepass"
CONTAINER="hj-proxy-validate-pg"
SCRATCH_DB="hj_validate_$(date +%s)"

PY="python3"
[ -x .venv/bin/python ] && PY=".venv/bin/python"

log() { echo ">> $*"; }
die() { echo "XX $*" >&2; exit 1; }
cleanup() {
    if [ "${STARTED_CONTAINER:-0}" -eq 1 ]; then
        docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

host_mode_url() {
    # Verifica conectividad y crea la BD scratch con asyncpg (no requiere psql)
    PGHOST="${PGHOST:-127.0.0.1}"; PGPORT="${PGPORT:-5432}"; PGUSER="${PGUSER:-postgres}"; PGPASSWORD="${PGPASSWORD:-}"
    "$PY" <<PYEOF
import asyncio, sys
import asyncpg
async def main():
    c = await asyncpg.connect(host="${PGHOST}", port=${PGPORT}, user="${PGUSER}", password="${PGPASSWORD}", database="postgres")
    v = await c.fetchval("SELECT setting FROM pg_settings WHERE name='server_version'")
    print(f"PostgreSQL servidor: {v}", file=sys.stderr)
    await c.execute('DROP DATABASE IF EXISTS ${SCRATCH_DB}')
    await c.execute('CREATE DATABASE ${SCRATCH_DB}')
    await c.close()
asyncio.run(main())
PYEOF
    if [ -n "$PGPASSWORD" ]; then
        echo "postgresql+asyncpg://${PGUSER}:${PGPASSWORD}@${PGHOST}:${PGPORT}/${SCRATCH_DB}"
    else
        echo "postgresql+asyncpg://${PGUSER}@${PGHOST}:${PGPORT}/${SCRATCH_DB}"
    fi
}

docker_mode_url() {
    command -v docker >/dev/null 2>&1 || die "Modo --docker requiere docker."
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    log "Levantando postgres:16-alpine efímero (127.0.0.1:${PORT})…"
    docker run -d --rm --name "$CONTAINER" \
        -e POSTGRES_PASSWORD="$PASS" \
        -p "127.0.0.1:${PORT}:5432" postgres:16-alpine >/dev/null
    STARTED_CONTAINER=1
    for _ in $(seq 1 30); do
        docker exec "$CONTAINER" pg_isready -U postgres >/dev/null 2>&1 && break
        sleep 1
    done
    docker exec "$CONTAINER" psql -U postgres -c "DROP DATABASE IF EXISTS $SCRATCH_DB" -c "CREATE DATABASE $SCRATCH_DB" >/dev/null
    echo "postgresql+asyncpg://postgres:${PASS}@127.0.0.1:${PORT}/${SCRATCH_DB}"
}

log "Validación PostgreSQL real (BUG-001 guard) — modo ${MODE}"
if [ "$MODE" = "--docker" ]; then
    TEST_URL="$(docker_mode_url)"
elif [ "$MODE" = "--host" ]; then
    TEST_URL="$(host_mode_url)"
else
    die "Modo desconocido: $MODE (usa --docker o --host)"
fi
export TEST_POSTGRES_URL="$TEST_URL"

log "1/3) Migraciones Alembic desde BD vacía + esquema + round-trip (pytest)…"
"$PY" -m pytest tests/integration/test_postgres_migrations.py -v 2>&1 | tail -5

log "2/3) Arranque de la app + health check (APP_ENV=production, sin BOT_TOKEN)…"
API_PORT=18010 BOT_TOKEN= APP_ENV=production HPROXY_API_MODE=mock NOWPAYMENTS_SANDBOX=true \
    DATABASE_URL="$TEST_URL" "$PY" -m app.main > /tmp/hj_validate_app.log 2>&1 &
APP_PID=$!
health_ok=""
for _ in $(seq 1 20); do
    if curl -fsS "http://127.0.0.1:18010/health" > /tmp/hj_validate_health.json 2>/dev/null; then health_ok=1; break; fi
    sleep 1
done
kill "$APP_PID" 2>/dev/null || true
[ -n "$health_ok" ] || { echo "-- logs de la app --"; tail -20 /tmp/hj_validate_app.log; die "La app no respondió /health sobre PostgreSQL."; }
log "Health: $(cat /tmp/hj_validate_health.json)"

log "3/3) Limpieza de la BD scratch (${SCRATCH_DB})…"
if [ "$MODE" = "--host" ]; then
    "$PY" <<PYEOF
import asyncio, sys
import asyncpg
async def main():
    c = await asyncpg.connect(host="${PGHOST:-127.0.0.1}", port=${PGPORT:-5432}, user="${PGUSER:-postgres}", password="${PGPASSWORD:-}", database="postgres")
    await c.execute('DROP DATABASE IF EXISTS ${SCRATCH_DB}')
    await c.close()
asyncio.run(main())
PYEOF
fi
echo ">> VALIDACIÓN POSTGRESQL COMPLETADA (migraciones + esquema + arranque + health)"
