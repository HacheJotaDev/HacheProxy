#!/usr/bin/env bash
# Actualización del proyecto: código nuevo + dependencias + migraciones + reinicio.
set -euo pipefail

echo "== HJ Proxy Store: actualización =="
echo ">> Descargando cambios…"
git pull --ff-only

echo ">> Reconstruyendo imagen…"
docker compose build --pull

echo ">> Aplicando migraciones…"
docker compose run --rm app alembic upgrade head

echo ">> Reiniciando servicios…"
docker compose up -d

echo ">> Verificando salud…"
sleep 5
curl -sf http://127.0.0.1:8000/health && echo " OK" || {
    echo "!! Health check falló; revisa: docker compose logs --tail=50 app"
    exit 1
}
echo "== Actualización completada =="
