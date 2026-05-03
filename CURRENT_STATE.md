# CURRENT_STATE.md — Estado actual del proyecto (2026-05-03)

## Lo que existe

### Infraestructura
- ✅ Backend en producción: `https://terracoreapp.co`
- ✅ Nginx con SSL (Let's Encrypt), HSTS, rate limiting
- ✅ PostgreSQL en Docker (sin puerto expuesto)
- ✅ `docker-compose.prod.yml` operativo

### Apps Django implementadas

| App | Modelos | ViewSet | Migrations |
|---|---|---|---|
| `accounts` | User, Tenant | JWT login/refresh | ✅ |
| `animals` | Animal | AnimalViewSet | ✅ |
| `inventory` | Supply, Tool | SupplyViewSet, ToolViewSet | ✅ |
| `production` | ProductionBatch | ProductionBatchViewSet | ✅ |
| `health` | VaccineRecord | VaccineRecordViewSet | ✅ |
| `dashboard` | — | DashboardView (read-only) | — |

### Auth
- ✅ JWT stateless (access + refresh)
- ✅ `tenant_id` extraído del JWT en cada request
- ✅ Multitenancy activa en todos los querysets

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

## Lo que falta

### Services pendientes
- ❌ `inventory/services.py` — lógica de negocio actualmente en `views.py`
- ❌ `accounts/services.py` — lógica de negocio actualmente en `views.py`

### Frontend
- ❌ No existe. No hay ETA.

### Mobile
- ❌ No existe. No hay ETA.

## Deuda técnica conocida

- `inventory/services.py` y `accounts/services.py` pendientes — lógica de negocio actualmente en `views.py`
