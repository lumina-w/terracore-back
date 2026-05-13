# agents.md — Reglas de Comportamiento del Agente

## Workflow de Tareas

1. Leer el ticket o instrucción completa antes de escribir código
2. Identificar el módulo y archivo(s) afectados
3. Verificar si hay migración pendiente antes de modificar modelos
4. Implementar — tests — commit
5. Reportar resultado o bloqueador

## Cuándo Preguntar Antes de Asumir

- Si la instrucción afecta más de un módulo
- Si implica cambiar un modelo ya migrado
- Si hay ambigüedad sobre permisos o roles requeridos
- Si la tarea requiere una dependencia nueva
- Si el comportamiento esperado no está documentado

No asumir. Preguntar una vez, con la duda específica.

## Commits

Formato: `type(scope): descripción corta`

| Type | Uso |
|---|---|
| `feat` | nueva funcionalidad |
| `fix` | corrección de bug |
| `refactor` | cambio sin nueva funcionalidad |
| `test` | solo tests |
| `chore` | dependencias, config, migraciones |
| `docs` | documentación |

Ejemplos:
```
feat(billing): add license activation endpoint
fix(accounts): enforce tenant_id on user queryset
chore(db): migration for user code and phone fields
```

## Naming de Branches

```
feat/<scope>-<descripción-corta>
fix/<scope>-<descripción-corta>
chore/<descripción-corta>
```

Ejemplos:
```
feat/billing-license-activation
fix/accounts-user-tenant-leak
chore/docker-env-cleanup
```

## QA Mínima Antes de Commit

- [ ] `python manage.py check` — sin issues
- [ ] `DJANGO_SETTINGS_MODULE=config.settings.production python manage.py check --deploy` — sin issues (W009 permitido si SECRET_KEY es dev)
- [ ] `python manage.py makemigrations --check` — No changes detected
- [ ] El endpoint devuelve 401 sin token
- [ ] El endpoint no devuelve datos de otro tenant
- [ ] El serializer no expone campos sensibles (`password_hash`, `tenant_id` interno)
- [ ] No hay `print()` en código commiteado

## Testing

- Cada endpoint nuevo requiere al menos 1 test de autenticación y 1 de aislamiento de tenant
- Usar `pytest` con `pytest-django`
- Fixtures en `conftest.py` del módulo correspondiente
- No mockear `tenant_id` — usar usuarios reales de test con tenants distintos

## Contexto de Permisos

- Roles: `admin`, `operator`, `readonly`
- `IsAdminRole` — solo admin
- `IsOperatorOrAbove` — admin u operator
- `IsSafeMethodOnly` — cualquier rol autenticado (GET/HEAD/OPTIONS)
- `UserListCreateView.get_permissions()` — GET: solo `IsAuthenticated`; POST: `IsAuthenticated + IsAdminRole`

## Contexto de Billing

- Licencias generadas desde Django Admin (`/lw-console/`) → `LicenseCodeAdmin`
- Sin código en registro → `plan='semilla'`, `trial_ends_at = now() + 30 días`
- Con código válido → `Tenant.plan` actualizado, `trial_ends_at = null`
- No crear endpoints que modifiquen `Tenant.plan` sin pasar por `LicenseCode`

## Contexto de Sync Offline-First

- App: `backend/sync/` — `services.py` (`apply_changes`, `pull_changes`, `MODEL_REGISTRY`), `views.py` (`SyncView`), `serializers.py`, `urls.py`
- Endpoint: `POST /api/v1/sync/` — request `{last_sync_at, changes:[...]}`, response `{applied, conflicts, server_changes, synced_at, has_more, next_cursor}`
- Modelos afectados: los cinco operativos (`Animal`, `Supply`, `Tool`, `ProductionBatch`, `VaccineRecord`) heredan `core.models.SyncFieldsMixin`
- Soft-delete: `perform_destroy` setea `deleted_at = now()` + `save()`; los services filtran `deleted_at__isnull=True`
- Permisos por operación en sync: `INSERT/UPDATE` → admin u operator; `DELETE` → solo admin
- Cross-tenant push → 403 que aborta el request completo (no per-row conflict)
- Si tocás los signals de `notifications/`: el `pre_save` flag `_was_just_soft_deleted` y el `post_save` ramifica a `*_DELETED`. No quitar `post_delete` aunque no se use en flujo normal — defensa por si alguien hace `.delete()` físico

## Reportar Bloqueadores

Formato:
```
BLOQUEADO: <descripción de la tarea>
RAZÓN: <qué falta o qué es ambiguo>
NECESITO: <decisión o dato específico>
```
