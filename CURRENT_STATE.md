# CURRENT_STATE.md — Estado actual del proyecto (2026-05-07)

## Lo que existe

### Infraestructura
- ✅ Backend en producción: `https://terracoreapp.co` (Hostinger VPS, IP `2.24.66.223`)
- ✅ Frontend deployado en producción: misma IP `2.24.66.223`, servido por Nginx
- ✅ Nginx con SSL (Let's Encrypt), HSTS, rate limiting
- ✅ CORS headers en Nginx para React frontend (`https://terracore.app`)
- ✅ PostgreSQL en Docker (sin puerto expuesto)
- ✅ `docker-compose.prod.yml` operativo
- ✅ GitHub Actions CI/CD: pytest en PR + deploy automático a Hostinger vía SSH

### Apps Django implementadas

| App | Modelos | ViewSet / Views | Migrations |
|---|---|---|---|
| `core` | Tenant | — | ✅ (0002) |
| `accounts` | User, PasswordResetToken, EmailConfirmationToken | RegisterView, ConfirmEmailView, LoginView, RefreshView, LogoutView, GoogleOAuthView, ForgotPasswordView, ResetPasswordView, UserListCreateView, UserDetailView, UserResetPasswordView, MeView, ChangePasswordView | ✅ (0006) |
| `animals` | Animal | AnimalViewSet | ✅ (0002) |
| `inventory` | Supply, Tool | SupplyViewSet, ToolViewSet | ✅ |
| `production` | ProductionBatch | ProductionBatchViewSet | ✅ |
| `health` | VaccineRecord | VaccineRecordViewSet | ✅ (0002) |
| `dashboard` | — | DashboardView (read-only) | — |
| `billing` | LicenseCode | TenantStatusView, ActivateLicenseView | ✅ (0001) |

### Auth — completado

| Feature | Estado |
|---|---|
| Registro con email + `license_code` opcional | ✅ `POST /api/v1/auth/register/` |
| Confirmación de email (código 6 dígitos, expira 15 min) | ✅ `POST /api/v1/auth/confirm-email/` |
| Login JWT (access + refresh con `tenant_id` y `role`) | ✅ `POST /api/v1/auth/login/` |
| Refresh token | ✅ `POST /api/v1/auth/refresh/` |
| Logout (blacklist refresh) | ✅ `POST /api/v1/auth/logout/` |
| OAuth Google | ✅ `POST /api/v1/auth/google/` |
| Forgot password (envía token por email) | ✅ `POST /api/v1/auth/forgot-password/` |
| Reset de contraseña con token | ✅ `POST /api/v1/auth/reset-password/` |

Flujo: registro crea `Tenant` + `User` (`is_active=False`) + aplica licencia o inicia trial 30 días → confirmación email activa usuario y devuelve JWT → login normal desde ahí.

### Gestión de Usuarios (solo admin)

| Feature | Estado |
|---|---|
| Listar usuarios del tenant | ✅ `GET /api/v1/auth/users/` |
| Crear usuario (envía email de reset) | ✅ `POST /api/v1/auth/users/` |
| Editar usuario | ✅ `PATCH /api/v1/auth/users/<uuid>/` |
| Eliminar usuario | ✅ `DELETE /api/v1/auth/users/<uuid>/` |
| Reenviar link de reset a usuario | ✅ `POST /api/v1/auth/users/<uuid>/reset-password/` |
| Perfil propio (`/me/`) | ✅ `GET/PATCH /api/v1/auth/users/me/` |
| Cambio de contraseña propio | ✅ `POST /api/v1/auth/users/me/change-password/` |

### Billing

| Feature | Estado |
|---|---|
| Estado del plan/trial del tenant | ✅ `GET /api/v1/billing/status/` |
| Activar licencia | ✅ `POST /api/v1/billing/activate/` |
| LicenseCode admin (generación desde Django Admin) | ✅ |
| Plan y `trial_ends_at` en Tenant | ✅ |
| `license_code` en registro | ✅ |

### SMTP
- ✅ Gmail vía variables de entorno (`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`)
- ✅ `accounts/services.py`: `send_confirmation_email`, `send_password_reset_email`

### Permisos por rol
- ✅ `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly` en `core/permissions.py`
- ✅ Aplicados en todos los ViewSets: `animals`, `inventory`, `production`, `health`, `dashboard`
- ✅ `UserListCreateView`: GET abierto a cualquier autenticado, POST solo admin

### Tests
- ✅ `backend/tests/test_auth.py`
- ✅ `backend/tests/test_roles.py`
- ✅ `backend/tests/test_tenant_isolation.py`
- ✅ `backend/tests/test_dashboard.py`

### Services
- ✅ `animals/services.py`
- ✅ `production/services.py`
- ✅ `health/services.py`
- ✅ `dashboard/services.py`
- ✅ `inventory/services.py`
- ✅ `accounts/services.py` — `blacklist_refresh_token`, `send_confirmation_email`, `send_password_reset_email`, `generate_tokens_for_user`

### Waitlist
- ✅ `POST /api/v1/waitlist/` — agrega email a Brevo (implementado en `config/urls.py`)

### Admin Django
- ✅ `LicenseCodeAdmin` con acciones para generar códigos por plan
- ✅ Panel en `/lw-console/`

## Lo que falta

### Features no implementados

- ❌ Importación masiva desde Excel/CSV (Animals, Supplies, Tools)
- ❌ Trazabilidad `GET /animals/{id}/timeline/` y `/trace/` (no existen en ningún ViewSet)
- ❌ Dashboard diferenciado por plan (el endpoint actual devuelve métricas fijas para todos)
- ❌ Dashboard multifinca
- ❌ API externa con API key + rate limiting (solo Enterprise)
- ❌ VaccineSchedule (modelo no existe — `expires_at` en VaccineRecord es campo simple sin side effects automáticos)
- ❌ Descuento automático de insumo al registrar vacuna
- ❌ Funcionalidad offline + sync PWA

### Mobile
- ❌ No existe. No hay ETA.
