# CURRENT_STATE.md — Estado actual del proyecto (2026-05-08)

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

| App | Modelos | ViewSet / Views | Última migración |
|---|---|---|---|
| `core` | Tenant | — | `0002_tenant_trial_ends_at` |
| `accounts` | User, PasswordResetToken, EmailConfirmationToken | RegisterView, ConfirmEmailView, LoginView, RefreshView, LogoutView, GoogleOAuthView, ForgotPasswordView, ResetPasswordView, UserListCreateView, UserDetailView, UserResetPasswordView, MeView, ChangePasswordView | `0009_user_avatar` |
| `animals` | Animal | AnimalViewSet | `0003_animal_purchase_price` |
| `inventory` | Supply, Tool | SupplyViewSet, ToolViewSet | `0004_supply_unit_cost_tool_maintenance_cost_and_more` |
| `production` | ProductionBatch | ProductionBatchViewSet | `0003_productionbatch_sale_price` |
| `health` | VaccineRecord | VaccineRecordViewSet | `0003_vaccinerecord_treatment_cost` |
| `dashboard` | — | DashboardView (solo lectura) | — |
| `finance` | — | FinanceSummaryView (solo lectura) | — |
| `billing` | LicenseCode | TenantStatusView, ActivateLicenseView | `0001_initial` |
| `notifications` | Notification | NotificationListView, MarkReadView | `0001_initial` |

### Auth — completado

| Feature | Estado |
|---|---|
| Registro con email + `license_code` opcional | ✅ `POST /api/v1/auth/register/` |
| Confirmación de email (código 6 dígitos, expira 15 min) | ✅ `POST /api/v1/auth/confirm-email/` |
| Login JWT (access + refresh con `tenant_id` y `role`) | ✅ `POST /api/v1/auth/login/` |
| Refresh token | ✅ `POST /api/v1/auth/refresh/` |
| Logout (blacklist refresh) | ✅ `POST /api/v1/auth/logout/` |
| OAuth Google (access_token → userinfo) | ✅ `POST /api/v1/auth/google/` |
| Forgot password (envía token por email) | ✅ `POST /api/v1/auth/forgot-password/` |
| Reset de contraseña con token | ✅ `POST /api/v1/auth/reset-password/` |

Flujo: registro crea `Tenant` + `User` (`is_active=False`) + aplica licencia o inicia trial 30 días → confirmación email activa usuario y devuelve JWT → login normal desde ahí.

### Gestión de Usuarios

| Feature | Estado |
|---|---|
| Listar usuarios del tenant | ✅ `GET /api/v1/auth/users/` |
| Crear usuario (envía email de reset) | ✅ `POST /api/v1/auth/users/` (solo admin) |
| Editar usuario | ✅ `PATCH /api/v1/auth/users/<uuid>/` (solo admin) |
| Eliminar usuario | ✅ `DELETE /api/v1/auth/users/<uuid>/` (solo admin) |
| Reenviar link de reset a usuario | ✅ `POST /api/v1/auth/users/<uuid>/reset-password/` (solo admin) |
| Perfil propio (`/me/`) | ✅ `GET/PATCH /api/v1/auth/users/me/` |
| Cambio de contraseña propio | ✅ `POST /api/v1/auth/users/me/change-password/` |

Campos de usuario: `id`, `code` (USR-NNN), `full_name`, `email`, `role`, `phone`, `job_title`, `cargo`, `documento`, `direccion`, `avatar`, `is_active`, `date_joined`, `last_login`.

### Módulos operativos

Todos los módulos implementan CRUD completo + importación masiva:

| Módulo | Endpoint base | Filtros soportados |
|---|---|---|
| Animals | `/api/v1/animals/` | `type`, `health_status`, `new_month=true`, `exclude_dead=true` |
| Supplies | `/api/v1/inventory/supplies/` | `low_stock=true` |
| Tools | `/api/v1/inventory/tools/` | — |
| Production | `/api/v1/production/batches/` | `product_type`, `date__gte`, `date__lte` |
| Health | `/api/v1/health/vaccines/` | `expired=true`, `due_soon=true`, `animal_id` |

Importación masiva: `POST /{base}/import/` — `{records: [...]}`, transacción atómica con savepoint, éxito parcial permitido, retorna `{created, errors, total}`.

### Finance

- ✅ `GET /api/v1/finance/summary/` — resumen financiero del mes: ingresos (producción × precio venta), gastos de salud, utilidad estimada, valor de inventario, valor de herramientas, valor del hato. Sin modelos propios — agrega sobre animals/inventory/production/health.

### Billing

| Feature | Estado |
|---|---|
| Estado del plan/trial del tenant | ✅ `GET /api/v1/billing/status/` |
| Activar licencia | ✅ `POST /api/v1/billing/activate/` |
| LicenseCode admin (generación desde Django Admin) | ✅ |
| Plan y `trial_ends_at` en Tenant | ✅ |
| `license_code` en registro | ✅ |

### Notifications

- ✅ `GET /api/v1/notifications/` — lista notificaciones (`{count (unread), notifications}`); por defecto últimas 15; `?all=true` devuelve todas
- ✅ `POST /api/v1/notifications/read/` — marca leídas: body `{ids: [...]}` o vacío (marca todas)
- ✅ Señales `post_save`/`post_delete` en Animal, Supply, Tool, ProductionBatch, VaccineRecord → crea notificaciones para todos los admins del tenant
- ✅ `stock_low` notification automática cuando `supply.quantity <= supply.min_quantity`
- ✅ Actor identificado vía thread-local en `notifications/authentication.py`
- ✅ 19 tipos de notificación: `animal_*`, `supply_*`, `tool_*`, `batch_*`, `vaccine_*`, `stock_low`, `csv_import_*`

### Core / Infraestructura

- ✅ `core/permissions.py`: `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly`
- ✅ `core/audit.py`: `log_action` — structured log en `terracore.audit` para CREATE/DELETE
- ✅ `core/validators.py`: `validate_not_future(value, field_name)` — usado en serializers de animals, inventory, production, health, accounts
- ✅ `TenantMiddleware` extrae tenant del JWT en cada request
- ✅ `JWTAuthenticationWithUser` — custom auth class que registra actor en thread-local para señales

### SMTP
- ✅ Gmail vía variables de entorno (`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`)
- ✅ `accounts/services.py`: `send_confirmation_email`, `send_password_reset_email`

### Tests
- ✅ `backend/tests/test_auth.py`
- ✅ `backend/tests/test_roles.py`
- ✅ `backend/tests/test_tenant_isolation.py`
- ✅ `backend/tests/test_dashboard.py`

### Waitlist
- ✅ `POST /api/v1/waitlist/` — agrega email a Brevo (implementado en `config/urls.py`)

### Admin Django
- ✅ `LicenseCodeAdmin` con acciones para generar códigos por plan
- ✅ Panel en `/lw-console/` (no `/admin/`)
- ✅ `TenantAdmin` con MRR estimado por plan

## Lo que falta

### Features no implementados

- ❌ Stock movement system (`InsumoMovimiento` model, entradas/salidas con historial)
- ❌ Selector de insumos/responsable en LoteForm (actualmente texto libre)
- ❌ Endpoint "por animal" con resumen de vacunas (total, última aplicación, próximo vencimiento)
- ❌ Filtros de texto en vacunas (`vaccine_name`, `responsible`, animal `name`/`code`)
- ❌ Dashboard diferenciado por plan (el endpoint actual devuelve métricas fijas para todos)
- ❌ Dashboard multifinca
- ❌ API externa con API key + rate limiting (solo Enterprise)
- ❌ VaccineSchedule (modelo no existe — `expires_at` es campo simple sin side effects automáticos)
- ❌ Descuento automático de insumo al registrar vacuna
- ❌ Funcionalidad offline + sync PWA

### Mobile
- ❌ No existe. No hay ETA.
