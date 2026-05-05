# Backend Deployment Checklist — Frontend Integration

## Antes de hacer commit: agregar el submodule

El submodule **no pudo clonarse automáticamente** porque el ambiente de CI no tiene credenciales de GitHub configuradas. Valentina debe correr este comando manualmente:

```bash
# Desde la raíz del repo (TerraCore-App-Backend/)
git submodule add https://github.com/lumina-w/TerraCore-App-Frontend backend/frontend
```

**Verificar que funcionó:**

```bash
# Debe mostrar [submodule "backend/frontend"]
cat .gitmodules

# Debe existir
ls -la backend/frontend/.git

# Debe existir (el build ya fue corrido en el frontend)
ls -la backend/frontend/dist
```

---

## Verificar todos los archivos nuevos/modificados

```bash
git status
```

Debe mostrar estos cambios sin commitear:

| Archivo | Estado |
|---------|--------|
| `.gitmodules` | nuevo (creado por git submodule add) |
| `backend/frontend` | nuevo (submodule) |
| `backend/Dockerfile.nginx` | nuevo |
| `backend/docker-compose.prod.yml` | modificado |
| `backend/nginx/nginx.prod.conf` | modificado |
| `backend/.env.example` | modificado |
| `.gitignore` | modificado |
| `BACKEND_DEPLOYMENT_CHECKLIST.md` | nuevo |

---

## Verificar archivos clave

```bash
# Dockerfile.nginx existe
ls -la backend/Dockerfile.nginx

# nginx conf tiene location / (frontend) y location /api/v1/ (Django)
grep -n "location" backend/nginx/nginx.prod.conf

# docker-compose.prod.yml usa build en lugar de image para nginx
grep -A4 "nginx:" backend/docker-compose.prod.yml

# docker-compose syntax válida (sin errores)
docker-compose -f backend/docker-compose.prod.yml config > /dev/null && echo "OK"
```

---

## Qué cambió en cada archivo

### `backend/Dockerfile.nginx` (nuevo)
Multi-stage build: Stage 1 compila el frontend con Node 20, Stage 2 copia el `dist/` a Nginx 1.27-alpine.

### `backend/docker-compose.prod.yml`
Servicio `nginx` ahora usa `build: { context: ., dockerfile: Dockerfile.nginx }` en lugar de `image: nginx:alpine`. El volumen de nginx.prod.conf se eliminó porque la imagen lo embebe en el build.

### `backend/nginx/nginx.prod.conf`
- `location /` ahora sirve el SPA de React desde `/usr/share/nginx/html` con `try_files` (SPA routing).
- `location /api/v1/` movido y limpiado — proxea a Django en `web:8000`.
- CSP overrideada en `location /` para que React pueda cargar scripts/estilos (el nivel de servidor tiene `default-src 'none'`).

### `backend/.env.example`
Agregadas variables: `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `EMAIL_*`.

### `.gitignore`
Agregados: `.env.local`, `.env.development`, `.env.production`, `.env*.local`, `postgres_data/`, `*.log`, `logs/`.

---

## Hacer el commit

```bash
# Stage todo
git add .gitmodules backend/frontend backend/Dockerfile.nginx \
  backend/docker-compose.prod.yml backend/nginx/nginx.prod.conf \
  backend/.env.example .gitignore BACKEND_DEPLOYMENT_CHECKLIST.md

# Verificar staged
git diff --cached --stat

# Commit
git commit -m "feat: integrate frontend as submodule + nginx static serving"

# Push
git push origin features/front-for-prod
```

---

## Troubleshooting

**`git submodule add` falla por auth:**
- Si usas HTTPS: verifica `git config --global credential.helper` o usa SSH.
- Si usas SSH: asegúrate de que tu clave SSH está en `~/.ssh/id_rsa` (o `id_ed25519`) y en tu cuenta de GitHub.

**`backend/frontend/dist` no existe:**
- El frontend aún no ha corrido `npm run build`. En el equipo del frontend: `cd frontend && npm ci && npm run build`.

**`docker-compose config` falla:**
- Verificar que `docker-compose` está instalado: `docker-compose --version`.

**Nginx no sirve el frontend en producción:**
- Verificar que `backend/frontend/dist/index.html` existe antes del build de Docker.
- Revisar logs: `docker logs terracore-nginx`.
