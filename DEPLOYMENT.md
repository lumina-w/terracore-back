# DEPLOYMENT.md — Deploy en Hostinger VPS

## Datos del servidor

| Campo | Valor |
|---|---|
| Provider | Hostinger VPS |
| IP | `2.24.66.223` |
| Domain | `terracoreapp.co`, `app.terracoreapp.co` |
| OS | Ubuntu |
| User | `root` (o usuario con sudo) |
| App path | `/home/terracore/` |

## Requisitos previos

- Docker + Docker Compose instalados en el VPS
- DNS apuntando `terracoreapp.co` y `app.terracoreapp.co` → `2.24.66.223`
- Certbot instalado para Let's Encrypt

## Pasos de deploy (primera vez)

### 1. Clonar el repo

```bash
cd /home/terracore
git clone https://github.com/lumina-w/TerraCore-App-Backend .
```

### 2. Configurar `.env`

```bash
cp backend/.env.example backend/.env
# Editar backend/.env con valores reales de producción:
#   SECRET_KEY, DB_NAME, DB_USER, DB_PASSWORD
#   ALLOWED_HOSTS=terracoreapp.co,app.terracoreapp.co
#   DJANGO_SETTINGS_MODULE=config.settings.production
#   DEBUG=False
#
# Email (SMTP Gmail):
#   EMAIL_HOST_USER=cuenta@gmail.com
#   EMAIL_HOST_PASSWORD=app-password-16-chars
#   DEFAULT_FROM_EMAIL=TerraCore <cuenta@gmail.com>
#   EMAIL_HOST=smtp.gmail.com          # default
#   EMAIL_PORT=587                     # default
#   EMAIL_USE_TLS=True                 # default
#
# OAuth Google:
#   GOOGLE_CLIENT_ID=<client_id>
#
# Waitlist:
#   BREVO_API_KEY=<key>
#   BREVO_LIST_ID=<numeric_id>
#
# Frontend URL (para emails de reset):
#   FRONTEND_URL=https://app.terracoreapp.co
```

### 3. Obtener certificado SSL

```bash
# Certbot debe correr con nginx detenido o en modo standalone
certbot certonly --standalone -d terracoreapp.co
certbot certonly --standalone -d app.terracoreapp.co
# Certs quedan en /etc/letsencrypt/live/terracoreapp.co/ y /etc/letsencrypt/live/app.terracoreapp.co/
```

### 4. Levantar servicios

```bash
cd /home/terracore/backend
docker compose -f docker-compose.prod.yml up -d --build
```

### 5. Migrar base de datos

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py migrate
```

### 6. Crear superusuario (primera vez)

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py createsuperuser
```

## Deploy de actualizaciones

```bash
cd /home/terracore/backend
git pull
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec web python manage.py migrate
```

## Servicios en docker-compose.prod.yml

| Servicio | Imagen | Puerto externo |
|---|---|---|
| `db` | `postgres:16-alpine` | ninguno (interno) |
| `web` | `Dockerfile.prod` | ninguno (interno) |
| `nginx` | `nginx:alpine` | `80`, `443` |

## Nginx

- `nginx.prod.conf` montado en `/etc/nginx/nginx.conf`
- HTTP → HTTPS redirect automático
- SSL via Let's Encrypt (`/etc/letsencrypt/live/terracoreapp.co/` y `/etc/letsencrypt/live/app.terracoreapp.co/`)
- CORS headers para React frontend (`https://app.terracoreapp.co`) — `Access-Control-Allow-Origin`, `Access-Control-Allow-Credentials`
- Rate limiting en `/api/v1/auth/login/` (5 req/min) y `/api/v1/auth/refresh/` (10 req/min)
- `/admin/` bloqueado (404); Django Admin en `/lw-console/`
- `/tc-internal-ops/` solo desde localhost

## CI/CD — GitHub Actions

Dos workflows en `.github/workflows/`:

### `ci.yml` — corre en push y PR a `main`
1. Setup Python 3.12 + cache pip
2. `pip install -r requirements/base.txt`
3. `django check --settings=config.settings.test`
4. `makemigrations --check` (falla si hay migraciones sin commitear)
5. `pytest --tb=short -q`

Variables de entorno inyectadas directamente en el workflow (valores de CI, no producción).

### `deploy.yml` — corre solo en push a `main`
1. SSH al VPS via `appleboy/ssh-action`
2. Ejecuta `/home/terracore/deploy.sh` en el servidor

**Secret requerido:** `HOSTINGER_PASSWORD` en GitHub → Settings → Secrets.

`deploy.sh` en el VPS debe hacer como mínimo:
```bash
cd /home/terracore
git pull
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec -T web python manage.py migrate
```

## Renovación de certificados

```bash
# Certbot auto-renueva con cron/systemd timer. Verificar con:
certbot renew --dry-run
```
