# CURRENT_STATE.md — Estado actual del proyecto (2026-05-05)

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
| `accounts` | User, Tenant, EmailConfirmationToken | RegisterView, ConfirmEmailView, LoginView, RefreshView, LogoutView | ✅ (0004) |
| `animals` | Animal | AnimalViewSet | ✅ |
| `inventory` | Supply, Tool | SupplyViewSet, ToolViewSet | ✅ |
| `production` | ProductionBatch | ProductionBatchViewSet | ✅ |
| `health` | VaccineRecord | VaccineRecordViewSet | ✅ |
| `dashboard` | — | DashboardView (read-only) | — |

### Auth — MVP completado (3/5)

| Feature | Estado |
|---|---|
| Registro con email | ✅ `POST /api/v1/auth/register/` |
| Confirmación de email (código 6 dígitos, expira 15 min) | ✅ `POST /api/v1/auth/confirm-email/` |
| Login JWT (access + refresh con `tenant_id` y `role`) | ✅ `POST /api/v1/auth/login/` |
| Refresh token | ✅ `POST /api/v1/auth/refresh/` |
| Logout (blacklist refresh) | ✅ `POST /api/v1/auth/logout/` |
| OAuth (Google / social) | ❌ pendiente |
| Reset de contraseña | ❌ pendiente |

Flujo completo: registro crea usuario con `is_active=False` + envía código SMTP → confirmación activa usuario y devuelve tokens JWT → login normal desde ahí.

### SMTP
- ✅ Gmail vía variables de entorno (`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`)
- ✅ `accounts/services.py:send_confirmation_email` — `fail_silently=False`

### Permisos por rol
- ✅ `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly` en `core/permissions.py`
- ✅ Aplicados en todos los ViewSets: `animals`, `inventory`, `production`, `health`, `dashboard`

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
- ✅ `accounts/services.py` — `blacklist_refresh_token`, `send_confirmation_email`, `generate_tokens_for_user`

## Lo que falta

### Auth
- ❌ OAuth / login social (Google)
- ❌ Reset de contraseña por email

### Próximos

- ❌ Importación masiva desde Excel/CSV (Animals, Supplies, Tools — todos los planes)
- ❌ Dashboards diferenciados por plan (Semilla / Profesional / Enterprise)
- ❌ Trazabilidad completa `GET /animals/{id}/trace/` (solo Enterprise, GlobalG.A.P.)
- ❌ API externa con API key + rate limiting (solo Enterprise)
- ❌ Vista consolidada multifinca `GET /dashboard/multifinca/` (solo Enterprise)
- ❌ Funcionalidad offline + sync PWA (todos los planes)
- ❌ Integración vacuna → descuento insumo automático + VaccineSchedule
- ❌ Super admin `/lw-console/` (Django Admin con Tenant + User configurados)
- ❌ Waitlist Brevo `POST /api/v1/waitlist/` (Profesional + Enterprise)

### Mobile
- ❌ No existe. No hay ETA.
