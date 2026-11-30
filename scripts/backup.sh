#!/usr/bin/env bash
# Respaldo diario de la base de datos con retención de 14 días.
# Cron sugerido (03:30): 30 3 * * * /opt/hj-proxy-store/scripts/backup.sh
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/var/backups/hj-proxy-store}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
mkdir -p "$BACKUP_DIR"

STAMP=$(date +%Y%m%d_%H%M%S)
FILE="$BACKUP_DIR/hjproxy_$STAMP.sql.gz"

echo ">> Volcando PostgreSQL…"
docker compose exec -T db pg_dump -U hjstore -d hjproxy | gzip > "$FILE"
echo ">> Backup creado: $FILE ($(du -h "$FILE" | cut -f1))"

echo ">> Purgando backups anteriores a $RETENTION_DAYS días…"
find "$BACKUP_DIR" -name "hjproxy_*.sql.gz" -mtime "+$RETENTION_DAYS" -delete

echo ">> Copia de seguridad completada."
