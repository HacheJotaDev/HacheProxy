# Instalación — HJ Proxy Store en Ubuntu 24.04 LTS

## Requisitos

- Ubuntu 24.04 LTS con 1-2 GB RAM (suficiente: la app es monoproceso y PostgreSQL va
  configurado con `shared_buffers=128MB`).
- Docker + Compose (el script lo instala) · Dominio con DNS apuntando a la VPS para webhooks.

## 1. Obtener el código

```bash
sudo apt update && sudo apt install -y git
sudo mkdir -p /opt/hj-proxy-store && sudo chown $USER /opt/hj-proxy-store
git clone https://github.com/HacheJotaDev/HacheProxy.git /opt/hj-proxy-store
cd /opt/hj-proxy-store
```

## 2. Configurar

```bash
bash scripts/install.sh          # instala Docker, crea .env desde .env.example
nano .env
```

Valores obligatorios:

| Variable | Dónde se obtiene |
| --- | --- |
| `BOT_TOKEN` | @BotFather → /newbot |
| `ADMIN_IDS` | Tu ID numérico (@userinfobot). Varios: `111,222` |
| `POSTGRES_PASSWORD` | Génerala (`openssl rand -base64 24`) |
| `HPROXY_API_KEY` | Dashboard de HProxy → Storefront → API access (tras aprobación de revendedor) |
| `NOWPAYMENTS_API_KEY` | account.nowpayments.io → API settings |
| `NOWPAYMENTS_IPN_SECRET` | account.nowpayments.io → Store settings (se muestra una sola vez) |
| `PUBLIC_BASE_URL` | `https://tu-dominio.com` (requerido para IPN en producción) |

El script genera automáticamente `NOWPAYMENTS_IPN_PATH_TOKEN` y `DATA_ENCRYPTION_KEY`.

## 3. Arrancar

```bash
bash scripts/install.sh          # build + docker compose up + alembic upgrade head
curl http://127.0.0.1:8000/health
docker compose logs -f app       # comprobar arranque del bot
```

## 4. HTTPS para webhooks

```bash
sudo apt install -y nginx certbot python3-certbot-nginx
sudo cp deploy/nginx.conf /etc/nginx/sites-available/hj-proxy-store
sudo nano /etc/nginx/sites-available/hj-proxy-store   # pon tu dominio
sudo ln -s /etc/nginx/sites-available/hj-proxy-store /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d tu-dominio.com
```

La URL completa del IPN es: `PUBLIC_BASE_URL + /webhook/nowpayments + / + NOWPAYMENTS_IPN_PATH_TOKEN`.
Configúrala en `ipn_callback_url` — **el bot ya lo hace automáticamente** al crear cada factura;
solo asegúrate de que `PUBLIC_BASE_URL` sea correcto y el dominio esté behind HTTPS.

## 5. Backups y operación

```bash
# Cron de backup diario 03:30 con retención 14 días
sudo crontab -e
30 3 * * * cd /opt/hj-proxy-store && bash scripts/backup.sh >> /var/log/hj-backup.log 2>&1
```

- Actualizar: `bash scripts/update.sh` (pull + build + migraciones + health).
- Restaurar: `bash scripts/restore.sh <archivo.sql.gz>` (pide confirmación explícita).
- Logs: `docker compose logs -f app` (rotación por Docker: 10 MB × 5).

## Desarrollo local sin Docker

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env      # deja las claves vacías → modo mock
python -m app.main
pytest
```

## Activación a producción comercial (checklist)

1. Cuenta HProxy aprobada como revendedor y rate card activa.
2. `HPROXY_API_MODE=live` + clave de revendedor con scope `act_as_reseller_customer`.
3. Claves NOWPayments de PRODUCCIÓN (`NOWPAYMENTS_SANDBOX=false`) + IPN secret.
4. Balance del revendedor con fondos; umbral de alerta configurado en el panel.
5. Catálogo sincronizado y productos aprobados (habilitados) desde el panel.
6. Pruebas en sandbox con montos pequeños verificadas end-to-end.
7. Solo entonces: panel → Mantenimiento → Aprovisionamiento real **ON**.
