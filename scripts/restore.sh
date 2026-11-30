#!/usr/bin/env bash
# Restauración de un backup (detiene la app, restaura, reinicia).
# Uso: ./restore.sh /var/backups/hj-proxy-store/hjproxy_YYYYMMDD_HHMMSS.sql.gz
set -euo pipefail

FILE="${1:-}"
if [ -z "$FILE" ] || [ ! -f "$FILE" ]; then
    echo "Uso: $0 <ruta-al-backup.sql.gz>"; exit 1
fi

echo "!! Esto REEMPLAZARÁ la base de datos actual por el contenido de $FILE"
read -r -p "Escribe RESTAURAR para continuar: " CONFIRM
[ "$CONFIRM" = "RESTAURAR" ] || { echo "Cancelado."; exit 1; }

echo ">> Deteniendo la app…"
docker compose stop app

echo ">> Restaurando…"
gunzip -c "$FILE" | docker compose exec -T db psql -U hjstore -d hjproxy

echo ">> Aplicando migraciones por seguridad…"
docker compose run --rm app alembic upgrade head

echo ">> Reiniciando…"
docker compose up -d
echo "== Restauración completada =="
