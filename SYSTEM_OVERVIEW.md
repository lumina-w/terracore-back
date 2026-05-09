# SYSTEM_OVERVIEW.md — Arquitectura y flujos del sistema

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.12, Django, Django REST Framework |
| Base de datos | PostgreSQL 16 (Docker, sin puerto expuesto) |
| Auth | JWT stateless — `djangorestframework-simplejwt` |
| Email | SMTP Gmail (confirmación de cuenta, reset de contraseña) |
| OAuth | Google OAuth vía `allauth` + `allauth.socialaccount` |
| Proxy | Nginx (SSL, CORS, rate limiting) |
| Containers | Docker + Docker Compose (`docker-compose.prod.yml`) |
| CI/CD | GitHub Actions (pytest + deploy SSH a Hostinger) |

---

## Flujo de autenticación completo

### 1. Registro

```
POST /api/v1/auth/register/
Body: { email, password, full_name, license_code? }
```

- `RegisterSerializer` valida campos
- Crea `Tenant` + `User` con `is_active=False`
- Si `license_code` presente: valida `LicenseCode`, aplica `plan`, `trial_ends_at=null`
- Si sin código: `plan='semilla'`, `trial_ends_at = now() + 30 días`
- `EmailConfirmationToken.create_for_user(user)` genera código 6 dígitos, expira en 15 min
- `send_confirmation_email(email, code)` envía el código vía SMTP Gmail
- Respuesta: `201` con mensaje de confirmación (sin tokens todavía)

### 2. Confirmación de email

```
POST /api/v1/auth/confirm-email/
Body: { code }
```

- `ConfirmEmailSerializer` busca token por código, valida con `is_valid()`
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

### 4. OAuth Google

```
POST /api/v1/auth/google/
Body: { access_token }
```

- Valida `access_token` contra `https://www.googleapis.com/oauth2/v1/userinfo`
- Si usuario no existe: crea `Tenant` + `User` con `is_active=True` (sin email confirmation)
- Si existe: login directo
- Respuesta: `200` con `{ access, refresh, is_new_user }`

### 5. Reset de contraseña

```
POST /api/v1/auth/forgot-password/
Body: { email }
→ Crea PasswordResetToken + envía email (silencioso si email no existe)

POST /api/v1/auth/reset-password/
Body: { token, new_password }
→ Valida token (expira 1 hora), actualiza contraseña, invalida todos los tokens pendientes del usuario
```

### 6. Refresh / Logout

```
POST /api/v1/auth/refresh/  Body: { refresh }  → devuelve nuevo access
POST /api/v1/auth/logout/   Body: { refresh }  → blacklistea refresh token → 205
```

---

## Multitenancy

- Cada `User` tiene FK a `Tenant`
- `tenant_id` se embebe en el JWT al hacer login/confirm
- El middleware extrae `tenant_id` del token en cada request — nunca del body ni URL
- Todo queryset base filtra por `tenant_id` antes de responder (`TenantManager`)

---

## Endpoints — resumen completo

| Método | URL | Auth | Descripción |
|---|---|---|---|
| POST | `/api/v1/auth/register/` | No | Crea tenant + usuario, envía código email |
| POST | `/api/v1/auth/confirm-email/` | No | Activa usuario, devuelve JWT |
| POST | `/api/v1/auth/login/` | No | Login, devuelve JWT |
| POST | `/api/v1/auth/refresh/` | No | Refresca access token |
| POST | `/api/v1/auth/google/` | No | OAuth Google |
| POST | `/api/v1/auth/forgot-password/` | No | Inicia reset de contraseña |
| POST | `/api/v1/auth/reset-password/` | No | Completa reset de contraseña |
| POST | `/api/v1/auth/logout/` | Sí | Blacklistea refresh token |
| GET/POST | `/api/v1/auth/users/` | Sí | Lista/crea usuarios del tenant |
| GET/PATCH | `/api/v1/auth/users/me/` | Sí | Perfil propio |
| POST | `/api/v1/auth/users/me/change-password/` | Sí | Cambio de contraseña |
| PATCH/DELETE | `/api/v1/auth/users/<uuid>/` | Admin | Edita/elimina usuario |
| POST | `/api/v1/auth/users/<uuid>/reset-password/` | Admin | Reenvía reset a usuario |
| GET | `/api/v1/billing/status/` | Sí | Estado del plan/trial |
| POST | `/api/v1/billing/activate/` | Sí (admin check) | Activa licencia |
| GET/POST/PUT/PATCH/DELETE | `/api/v1/animals/` | Sí | CRUD animales |
| GET/POST/PUT/PATCH/DELETE | `/api/v1/inventory/supplies/` | Sí | CRUD insumos |
| GET/POST/PUT/PATCH/DELETE | `/api/v1/inventory/tools/` | Sí | CRUD herramientas |
| GET/POST/PUT/PATCH/DELETE | `/api/v1/health/vaccines/` | Sí | CRUD registros vacuna |
| GET/POST/PUT/PATCH/DELETE | `/api/v1/production/batches/` | Sí | CRUD lotes producción |
| GET | `/api/v1/dashboard/` | Sí | Métricas agregadas del tenant |
| GET | `/api/v1/finance/summary/` | Sí | Resumen financiero del mes |
| GET | `/api/v1/notifications/` | Sí | Lista notificaciones del usuario |
| POST | `/api/v1/notifications/read/` | Sí | Marca notificaciones como leídas |
| POST | `/api/v1/{module}/import/` | `IsOperatorOrAbove` | Importación masiva (animals, inventory/supplies, inventory/tools, health/vaccines, production/batches) |
| POST | `/api/v1/waitlist/` | No | Agrega email a Brevo |
| GET | `/api/v1/health/` | No | Health check DB |

---

## Permisos por rol

Definidos en `core/permissions.py`:

| Clase | Acceso |
|---|---|
| `IsAdminRole` | Solo usuarios con `role=admin` |
| `IsOperatorOrAbove` | `admin` u `operator` |
| `IsSafeMethodOnly` | Solo métodos GET/HEAD/OPTIONS (cualquier rol) |

Roles disponibles: `admin`, `operator`, `readonly`.

---

## SMTP — Configuración

Variables de entorno en `config/settings/base.py`:

| Variable | Default | Descripción |
|---|---|---|
| `EMAIL_HOST` | `smtp.gmail.com` | Servidor SMTP |
| `EMAIL_PORT` | `587` | Puerto TLS |
| `EMAIL_USE_TLS` | `True` | TLS obligatorio |
| `EMAIL_HOST_USER` | — | Cuenta Gmail remitente |
| `EMAIL_HOST_PASSWORD` | — | App Password de Google (16 chars) |
| `DEFAULT_FROM_EMAIL` | — | Nombre + dirección en el From |

---

## JWT — Configuración

| Setting | Valor |
|---|---|
| `ACCESS_TOKEN_LIFETIME` | 15 minutos |
| `REFRESH_TOKEN_LIFETIME` | 7 días |
| `ROTATE_REFRESH_TOKENS` | True |
| `BLACKLIST_AFTER_ROTATION` | True |
| `UPDATE_LAST_LOGIN` | True |

---

## Estructura de apps

```
backend/
  config/
    settings/
      base.py        # Email, JWT, CORS, apps instaladas
      production.py  # CORS solo terracore.app, DEBUG=False, HSTS, SSL redirect
      local.py       # CORS localhost:5173, DEBUG=True
      staging.py     # staging DB
      test.py        # SQLite in-memory, sin email real
    api_router.py    # DefaultRouter central: animals, inventory/supplies, inventory/tools, production/batches, health/vaccines
    urls.py          # includes: accounts, billing, dashboard, finance, notifications, router, waitlist, health-check
  core/              # Tenant model, TenantMiddleware, TenantQuerySet, TenantManager, permissions, audit, validators
  accounts/          # User, PasswordResetToken, EmailConfirmationToken; auth + user management views/services
  animals/
  inventory/
  production/
  health/
  dashboard/         # métricas agregadas (solo lectura, sin modelos propios)
  finance/           # resumen financiero (solo lectura, sin modelos propios)
  billing/           # LicenseCode, TenantStatusView, ActivateLicenseView
  notifications/     # Notification model; señales post_save/post_delete; thread-local actor tracking
```
