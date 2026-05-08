# repo-structure.md — Estructura del Repositorio

## Árbol Principal

```
backend/
  config/
    api_router.py          # DefaultRouter central: animals, inventory/supplies, inventory/tools, production/batches, health/vaccines
    urls.py                # includes: accounts, billing, dashboard, router, waitlist, health-check
    settings/
      base.py              # configuración común
      local.py             # override dev (DEBUG=True, sin HTTPS)
      production.py        # override prod (HTTPS, cookies seguras, DEBUG=False)
      test.py              # SQLite in-memory
  core/                    # TenantMiddleware, TenantQuerySet, TenantManager, Tenant model, permissions, audit
  accounts/                # User, PasswordResetToken, EmailConfirmationToken
                           # auth views + user management views
                           # serializers.py (auth), serializers_users.py (CRUD usuarios)
  animals/                 # Animal, AnimalViewSet
  inventory/               # Supply, Tool, SupplyViewSet, ToolViewSet
  production/              # ProductionBatch, batch_code auto-generado
  health/                  # VaccineRecord, alertas de vencimiento
  dashboard/               # DashboardView, métricas agregadas (solo lectura)
  billing/                 # LicenseCode, TenantStatusView, ActivateLicenseView, LicenseCodeAdmin
  nginx/
    nginx.conf             # dev
    nginx.prod.conf        # prod — SSL Let's Encrypt, rate limiting, HSTS
  requirements/
    base.txt
    local.txt
  .env.example
  .dockerignore
  Dockerfile
  Dockerfile.prod
  docker-compose.yml       # dev — web + db, puerto 8000 directo, sin nginx
  docker-compose.prod.yml  # prod — web + db + nginx, puertos 80/443, container_name fijos
  manage.py
```

## Raíz del Repositorio

```
/
  backend/
  ops/
    backup-pg.sh   # cron-ready pg_dump → /opt/backups/postgres/ (daily 7d + weekly 4w)
    restore-pg.sh  # restore from .sql.gz into terracore-db container
  .gitignore
  CLAUDE.md
  README.md
  DEPLOYMENT.md
  CURRENT_STATE.md
  DATA_MODEL.md
  MODULES.md
  BUSINESS_MODEL.md
  SYSTEM_OVERVIEW.md
  agents.md
  design.md
  repo-structure.md
```

## Estructura Interna de Cada App

```
<app>/
  models.py
  serializers.py
  views.py
  services.py              # lógica de negocio (filtros, validaciones, agregaciones)
  urls.py
  admin.py
  migrations/
```

`accounts/` tiene además `serializers_users.py` (serializers para CRUD de usuarios) y `permissions.py`.

Tests centralizados en `backend/tests/`:
```
tests/
  conftest.py
  test_auth.py
  test_roles.py
  test_tenant_isolation.py
  test_dashboard.py
```

Permisos en `core/permissions.py`: `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly`.

## Migraciones actuales

| App | Última migración |
|---|---|
| `core` | `0002_tenant_trial_ends_at` |
| `accounts` | `0006_user_code_user_date_joined_user_phone` |
| `animals` | `0002_animal_created_at` |
| `inventory` | `0001_initial` |
| `production` | `0001_initial` |
| `health` | `0002_vaccinerecord_code_vaccinerecord_dose_and_more` |
| `billing` | `0001_initial` |

## Reglas de Organización

- Lógica de negocio en `services.py` — nunca en `views.py` ni `serializers.py`
- Un archivo de tests por capa (`test_api.py`, `test_services.py`)
- Migraciones generadas con `makemigrations`; manual solo cuando el detector interactivo bloquea CI
- Variables de entorno en `backend/.env.example` — documentadas, sin valores reales

## Convenciones de Naming

| Elemento | Convención |
|---|---|
| Modelos Django | PascalCase (`ProductionBatch`) |
| Serializers | `<Model>Serializer` |
| ViewSets | `<Model>ViewSet` |
| Variables env | `SCREAMING_SNAKE_CASE` |
