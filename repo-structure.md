# repo-structure.md — Estructura del Repositorio

## Árbol Principal

```
backend/
  config/
    api_router.py          # DefaultRouter central: animals, inventory/supplies, inventory/tools, production/batches, health/vaccines
    urls.py                # includes: accounts, billing, dashboard, finance, notifications, router, waitlist, health-check
    settings/
      base.py              # configuración común (JWT, CORS, email, apps)
      local.py             # override dev (DEBUG=True, CORS localhost)
      production.py        # override prod (HTTPS, HSTS, SSL redirect, DEBUG=False)
      staging.py           # override staging
      test.py              # SQLite in-memory
  core/                    # Tenant model, TenantMiddleware, TenantQuerySet, TenantManager, permissions, audit, validators
  accounts/                # User, PasswordResetToken, EmailConfirmationToken
                           # auth views + user management views
                           # serializers.py (auth), serializers_users.py (CRUD usuarios)
  animals/                 # Animal, AnimalViewSet; filtros: type, health_status, new_month, exclude_dead
  inventory/               # Supply, Tool, SupplyViewSet, ToolViewSet; filtro low_stock
  production/              # ProductionBatch, batch_code auto-generado; filtros: product_type, date range
  health/                  # VaccineRecord; filtros: expired, due_soon, animal_id
  dashboard/               # DashboardView, métricas agregadas (solo lectura, sin modelos)
  finance/                 # FinanceSummaryView, resumen financiero (solo lectura, sin modelos)
  billing/                 # LicenseCode, TenantStatusView, ActivateLicenseView, LicenseCodeAdmin
  notifications/           # Notification model; señales post_save/post_delete; thread-local actor tracking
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
| `accounts` | `0009_user_avatar` |
| `animals` | `0003_animal_purchase_price` |
| `inventory` | `0004_supply_unit_cost_tool_maintenance_cost_and_more` |
| `production` | `0003_productionbatch_sale_price` |
| `health` | `0003_vaccinerecord_treatment_cost` |
| `billing` | `0001_initial` |
| `notifications` | `0001_initial` |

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
