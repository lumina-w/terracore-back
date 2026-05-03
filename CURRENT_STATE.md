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

## Lo que falta

### Permisos por rol
- ❌ Clases `IsAdmin`, `IsOperator`, `IsReadOnly` no implementadas
- Actualmente todos los endpoints autenticados tienen el mismo nivel de acceso

### Tests
- ❌ `test_api.py` y `test_services.py` no existen en ninguna app

### Services
- ❌ `services.py` pendiente en la mayoría de apps (lógica en views por ahora)

### Frontend
- ❌ No existe. No hay ETA.

### Mobile
- ❌ No existe. No hay ETA.

## Deuda técnica conocida

- Merge conflict sin resolver en `CLAUDE.md` y `repo-structure.md` entre `HEAD` y `features/F0.1` (resuelto en 2026-05-03)
- `docker-compose.yml` en raíz solo tiene `db` — no tiene `web`. No usar para prod.
