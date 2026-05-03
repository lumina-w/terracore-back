# DEPLOYMENT.md — Deploy en Hostinger VPS

## Datos del servidor

| Campo | Valor |
|---|---|
| Provider | Hostinger VPS |
| IP | `2.24.66.223` |
| Domain | `terracoreapp.co` |
| OS | Ubuntu |
| User | `root` (o usuario con sudo) |
| App path | `/home/terracore/` |

## Requisitos previos

- Docker + Docker Compose instalados en el VPS
- DNS apuntando `terracoreapp.co` → `2.24.66.223`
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
#   SECRET_KEY, DB_NAME, DB_USER, DB_PASSWORD, ALLOWED_HOSTS=terracoreapp.co
#   DJANGO_SETTINGS_MODULE=config.settings.production
#   DEBUG=False
```

### 3. Obtener certificado SSL

```bash
# Certbot debe correr con nginx detenido o en modo standalone
certbot certonly --standalone -d terracoreapp.co
# Certs quedan en /etc/letsencrypt/live/terracoreapp.co/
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
- SSL via Let's Encrypt (`/etc/letsencrypt/live/terracoreapp.co/`)
- Rate limiting en `/api/v1/auth/login/` (5 req/min) y `/api/v1/auth/refresh/` (10 req/min)
- `/admin/` bloqueado (404)
- `/tc-internal-ops/` solo desde localhost

## Renovación de certificados

```bash
# Certbot auto-renueva con cron/systemd timer. Verificar con:
certbot renew --dry-run
```
