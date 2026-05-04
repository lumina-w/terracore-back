# SYSTEM_OVERVIEW.md — Arquitectura y flujos del sistema

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.12, Django, Django REST Framework |
| Base de datos | PostgreSQL 16 (Docker, sin puerto expuesto) |
| Auth | JWT stateless — `djangorestframework-simplejwt` |
| Email | SMTP Gmail (confirmación de cuenta) |
| Proxy | Nginx (SSL, CORS, rate limiting) |
| Containers | Docker + Docker Compose (`docker-compose.prod.yml`) |
| CI/CD | GitHub Actions (pytest + deploy SSH a Hostinger) |

---

## Flujo de autenticación completo

### 1. Registro

```
POST /api/v1/auth/register/
Body: { email, password, full_name, tenant_name }
```

- `RegisterSerializer` valida campos, crea `Tenant` + `User` con `is_active=False`
- `EmailConfirmationToken.create_for_user(user)` genera código 6 dígitos, expira en 15 min
- `send_confirmation_email(email, code)` envía el código vía SMTP Gmail
- Respuesta: `201` con mensaje de confirmación (sin tokens todavía)

### 2. Confirmación de email

```
POST /api/v1/auth/confirm-email/
Body: { email, code }
```

- `ConfirmEmailSerializer` busca usuario por email, valida token con `EmailConfirmationToken.is_valid()`
- Si válido: activa usuario (`is_active=True`), elimina token, llama `generate_tokens_for_user()`
- Respuesta: `200` con `{ access, refresh }`
- Si expirado o incorrecto: `400`

### 3. Login

```
POST /api/v1/auth/login/
Body: { email, password }
```

- `CustomTokenObtainPairSerializer` extiende `TokenObtainPairSerializer`
- Agrega `tenant_id` y `role` al payload del JWT
- Requiere `is_active=True` — rechaza usuarios no confirmados
- Respuesta: `200` con `{ access, refresh }`

### 4. Refresh

```
POST /api/v1/auth/refresh/
Body: { refresh }
```

- Estándar `simplejwt` — emite nuevo `access` token
- Respuesta: `200` con `{ access }`

### 5. Logout

```
POST /api/v1/auth/logout/
Headers: Authorization: Bearer <access>
Body: { refresh }
```

- Blacklistea el refresh token via `blacklist_refresh_token(token_str)`
- Respuesta: `205 Reset Content`

---

## Multitenancy

- Cada `User` tiene FK a `Tenant`
- `tenant_id` se embebe en el JWT al hacer login/confirm
- El middleware extrae `tenant_id` del token en cada request — nunca del body ni URL
- Todo queryset base filtra por `tenant_id` antes de responder

---

## Endpoints de auth — resumen

| Método | URL | Auth requerida | Descripción |
|---|---|---|---|
| POST | `/api/v1/auth/register/` | No | Crea usuario, envía código email |
| POST | `/api/v1/auth/confirm-email/` | No | Activa usuario, devuelve JWT |
| POST | `/api/v1/auth/login/` | No | Login, devuelve JWT |
| POST | `/api/v1/auth/refresh/` | No | Refresca access token |
| POST | `/api/v1/auth/logout/` | Sí (Bearer) | Blacklistea refresh token |

---

## Permisos por rol

Definidos en `core/permissions.py`:

| Clase | Acceso |
|---|---|
| `IsAdminRole` | Solo usuarios con `role=admin` |
| `IsOperatorOrAbove` | `admin` u `operator` |
| `IsSafeMethodOnly` | Solo métodos GET/HEAD/OPTIONS (cualquier rol) |

Aplicados en ViewSets de `animals`, `inventory`, `production`, `health`, `dashboard`.

---

## SMTP — Configuración

Variables de entorno leídas en `config/settings/base.py`:

| Variable | Default | Descripción |
|---|---|---|
| `EMAIL_HOST` | `smtp.gmail.com` | Servidor SMTP |
| `EMAIL_PORT` | `587` | Puerto TLS |
| `EMAIL_USE_TLS` | `True` | TLS obligatorio |
| `EMAIL_HOST_USER` | — | Cuenta Gmail remitente |
| `EMAIL_HOST_PASSWORD` | — | App Password de Google (16 chars) |
| `DEFAULT_FROM_EMAIL` | — | Nombre + dirección en el From |

---

## Estructura de apps

```
backend/
  config/
    settings/
      base.py        # Email, JWT, CORS, apps instaladas
      production.py  # CORS solo terracore.app, DEBUG=False
      local.py       # CORS localhost:5173, DEBUG=True
      test.py        # SQLite in-memory, sin email real
  core/              # Middleware, base querysets, Tenant model, permissions
  accounts/          # User, EmailConfirmationToken, auth views/services
  animals/
  inventory/
  production/
  health/
  dashboard/
```

---

## Estado OAuth / Reset password

| Feature | Estado |
|---|---|
| OAuth (Google/social) | ❌ pendiente |
| Reset de contraseña | ❌ pendiente |
