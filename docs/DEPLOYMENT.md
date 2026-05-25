# Deployment Guide — Hostinger VPS

TerraCore backend deploys to a Hostinger KVM VPS via Docker Compose,
PostgreSQL, Nginx, and Let's Encrypt SSL.

## Infrastructure

| Component | Details |
|-----------|---------|
| VPS | Hostinger KVM — IP `2.24.66.223` |
| OS | Ubuntu 24 LTS |
| Domain | `terracoreapp.co` / `app.terracoreapp.co` |
| Docker Compose | `backend/docker-compose.prod.yml` |
| Services | `db` (PostgreSQL 16) + `web` (Gunicorn) + `nginx` (reverse proxy + SSL) |
| Frontend | Served from `/home/terracore/landing/dist` via Nginx |

## One-time Setup

### 1. SSH into the VPS

```bash
ssh root@2.24.66.223
```

### 2. Clone the repo

```bash
mkdir -p /home/terracore
cd /home/terracore
git clone https://github.com/lumina-w/TerraCore-App-Backend.git backend
cd backend/backend
```

### 3. Configure environment

```bash
cp ../../.env.example ../../.env
nano ../../.env
```

Required production values:

```env
DJANGO_SETTINGS_MODULE=config.settings.production
SECRET_KEY=<generate: python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())">
DEBUG=False
ALLOWED_HOSTS=terracoreapp.co,app.terracoreapp.co,2.24.66.223

DB_NAME=terracore
DB_USER=terracore
DB_PASSWORD=<strong password>
DB_HOST=db
DB_PORT=5432

EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_HOST_USER=<gmail address>
EMAIL_HOST_PASSWORD=<app password>
DEFAULT_FROM_EMAIL=TerraCore <noreply@terracoreapp.co>
FRONTEND_URL=https://app.terracoreapp.co

BREVO_API_KEY=<from Brevo dashboard>
BREVO_LIST_ID=<numeric list ID>
```

### 4. SSL Certificate (Let's Encrypt)

```bash
apt install -y certbot
certbot certonly --standalone -d terracoreapp.co -d app.terracoreapp.co
# Certificates at /etc/letsencrypt/live/terracoreapp.co/
```

Nginx mounts `/etc/letsencrypt` read-only — no further config needed.

### 5. Build and start

```bash
cd /home/terracore/backend/backend
docker compose -f docker-compose.prod.yml build
docker compose -f docker-compose.prod.yml up -d
```

### 6. Database migrations

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py migrate --noinput
docker compose -f docker-compose.prod.yml exec web python manage.py collectstatic --noinput
```

### 7. Verify

```bash
curl https://terracoreapp.co/api/v1/health/
# {"status": "ok"}
```

## Ongoing Operations

### Deploy updates (automated via GitHub Actions)

Push to `main` triggers `deploy.yml`, which SSH-executes `/home/terracore/deploy.sh`.

For manual deploy:

```bash
cd /home/terracore/backend
git pull origin main
docker compose -f backend/docker-compose.prod.yml down
docker compose -f backend/docker-compose.prod.yml up -d --build
docker compose -f backend/docker-compose.prod.yml exec web python manage.py migrate
```

### Database backup

```bash
# Via ops/backup-pg.sh (run from repo root):
./ops/backup-pg.sh

# Or manually:
docker compose -f backend/docker-compose.prod.yml exec db \
  pg_dump -U terracore terracore > /backups/db-$(date +%Y%m%d-%H%M).sql
```

### Restore from backup

```bash
./ops/restore-pg.sh /backups/db-20260101-1200.sql
```

### Monitor logs

```bash
docker compose -f backend/docker-compose.prod.yml logs -f web
docker compose -f backend/docker-compose.prod.yml logs -f db
docker compose -f backend/docker-compose.prod.yml logs -f nginx
```

### SSL renewal (automatic)

Certbot auto-renews 30 days before expiry. Verify with:

```bash
certbot renew --dry-run
```

To force renewal and restart Nginx:

```bash
certbot renew --force-renewal
docker compose -f backend/docker-compose.prod.yml restart nginx
```

## Container Architecture

```
Internet → Nginx (:80/:443)
              ↓ proxy_pass
           web (Gunicorn :8000)
              ↓
           db (PostgreSQL :5432, internal only)
```

Nginx serves:
- `/api/v1/*` → proxied to `web:8000`
- `/static/*` → WhiteNoise via `web:8000`
- `/` → frontend SPA from `/usr/share/nginx/html`

## Troubleshooting

**Migrations fail on startup:** Run `docker compose exec web python manage.py showmigrations` — check for unapplied migrations.

**502 Bad Gateway:** Web container not healthy. Check `docker compose logs web`.

**SSL errors:** Check cert expiry: `openssl x509 -in /etc/letsencrypt/live/terracoreapp.co/cert.pem -noout -dates`.

**DB connection refused:** Check `DB_HOST=db` in `.env` (not `localhost` in Docker Compose).
