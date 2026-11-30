#!/usr/bin/env bash
# Instalación de HJ Proxy Store en Ubuntu 24.04 LTS (Docker + Compose)
set -euo pipefail

echo "== HJ Proxy Store: instalación =="
if ! command -v docker >/dev/null 2>&1; then
    echo ">> Instalando Docker…"
    sudo apt-get update -y
    sudo apt-get install -y ca-certificates curl gnupg
    sudo install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
    sudo apt-get update -y
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    sudo usermod -aG docker "$USER" || true
fi

if [ ! -f .env ]; then
    cp .env.example .env
    echo ">> Creado .env desde .env.example. EDÍTALO antes de continuar:"
    echo "   nano .env   (BOT_TOKEN, ADMIN_IDS, POSTGRES_PASSWORD, NOWPAYMENTS_*, PUBLIC_BASE_URL)"
    exit 0
fi

echo ">> Generando token de ruta del IPN si falta…"
.venv 2>/dev/null || true
if ! grep -q "^NOWPAYMENTS_IPN_PATH_TOKEN=.\+" .env; then
    TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
    sed -i "s|^NOWPAYMENTS_IPN_PATH_TOKEN=.*|NOWPAYMENTS_IPN_PATH_TOKEN=${TOKEN}|" .env
    echo "   NOWPAYMENTS_IPN_PATH_TOKEN generado."
fi
if ! grep -q "^DATA_ENCRYPTION_KEY=.\+" .env; then
    KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" 2>/dev/null || echo "")
    if [ -n "$KEY" ]; then
        sed -i "s|^DATA_ENCRYPTION_KEY=.*|DATA_ENCRYPTION_KEY=${KEY}|" .env
        echo "   DATA_ENCRYPTION_KEY generada."
    fi
fi

echo ">> Construyendo y arrancando servicios…"
docker compose up -d --build
echo ">> Estado:"
docker compose ps
echo ">> Logs: docker compose logs -f app"
echo ">> Health: curl http://127.0.0.1:8000/health"
