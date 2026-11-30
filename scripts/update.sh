#!/usr/bin/env bash
# Actualización del proyecto: código nuevo + dependencias + migraciones + reinicio.
#
# v1.0.2 (BUG-005): la comprobación de salud ya no es un `sleep 5` con un solo
# intento (daba "fallo" cuando el contenedor seguía iniciándose y healthy unos
# segundos después). Ahora:
#   - reintenta hasta 120 s a intervalos de 5 s,
#   - distingue "iniciándose…" de "fallo definitivo",
#   - detecta temprano contenedores en bucle de reinicio,
#   - interpreta el /health por componente (ok / degraded + detalles).
#
# No toca .env, contraseñas, claves ni volúmenes: solo git pull + build +
# migraciones + `docker compose up -d`.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/health}"
TIMEOUT="${HEALTH_TIMEOUT:-120}"   # segundos totales de espera
INTERVAL=5

echo "== HJ Proxy Store: actualización =="
echo ">> Descargando cambios…"
git pull --ff-only

echo ">> Reconstruyendo imagen…"
docker compose build --pull

echo ">> Aplicando migraciones…"
docker compose run --rm app alembic upgrade head

echo ">> Reiniciando servicios…"
docker compose up -d

echo ">> Esperando salud del servicio (timeout ${TIMEOUT}s)…"
TMPF="$(mktemp)"
trap 'rm -f "$TMPF"' EXIT

ELAPSED=0
while [ "$ELAPSED" -lt "$TIMEOUT" ]; do
    # Detección temprana de bucle de reinicio / contenedor caído
    APP_STATE="$(docker compose ps --all --format '{{.Name}} {{.Status}}' app 2>/dev/null || true)"
    if echo "$APP_STATE" | grep -qiE 'restarting|exited|dead'; then
        echo "!! El contenedor app está en mal estado: $APP_STATE"
        echo "!! Revisa: docker compose logs --tail=50 app"
        exit 1
    fi

    CODE="$(curl -s -o "$TMPF" -w '%{http_code}' "$HEALTH_URL" 2>/dev/null || echo 000)"
    STATUS="$(grep -o '"status":"[a-z]*"' "$TMPF" 2>/dev/null | head -1 | cut -d'"' -f4 || true)"

    if [ "$CODE" = "200" ] && [ "$STATUS" = "ok" ]; then
        echo ">> Servicio operativo (${ELAPSED}s): API, PostgreSQL, Telegram y conciliador OK."
        echo "== Actualización completada =="
        exit 0
    elif [ "$CODE" = "200" ] && [ "$STATUS" = "degraded" ]; then
        echo "!! Servicio arriba (${ELAPSED}s) pero DEGRADED; componentes:"
        python3 -c "
import json,sys
try:
    data = json.load(open('$TMPF'))
    for k, v in data.get('components', {}).items():
        print(f'   - {k}: {v}')
    for k in ('telegram_last_error', 'reconciler_last_error'):
        if data.get(k):
            print(f'   - {k}: {data[k]}')
except Exception:
    pass
" 2>/dev/null || cat "$TMPF"
        echo ">> La actualización (código + migraciones) terminó, pero revisa los componentes en rojo."
        echo ">> Logs: docker compose logs --tail=50 app"
        exit 2
    fi

    echo "   iniciándose… ${ELAPSED}s/${TIMEOUT}s (HTTP ${CODE})"
    sleep "$INTERVAL"
    ELAPSED=$((ELAPSED + INTERVAL))
done

echo "!! Fallo definitivo: sin health check OK tras ${TIMEOUT}s (no es solo arranque lento)."
echo "!! Estado de contenedores:"
docker compose ps --all 2>/dev/null || true
echo "!! Últimos logs de la app:"
docker compose logs --tail=50 app 2>/dev/null || true
exit 1
