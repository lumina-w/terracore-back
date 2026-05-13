# CLAUDE.md — TerraCore Runtime Context

## Deploy

✅ Backend en producción: **https://terracoreapp.co** (Hostinger VPS, IP `2.24.66.223`)

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.12, Django 6.0, Django REST Framework 3.17 |
| Base de datos | PostgreSQL 16 (Docker, sin puerto expuesto en prod) |
| Auth | JWT stateless (access + refresh token) — `djangorestframework-simplejwt` |
| Email | SMTP Gmail |
| OAuth | Google OAuth (access_token → userinfo endpoint) |
| Proxy | Nginx (SSL, CORS, rate limiting) |
| Containers | Docker, Docker Compose |
| CI/CD | GitHub Actions (pytest + deploy SSH a Hostinger) |

## Multitenancy

Cada modelo operativo tiene `tenant_id` (FK → Tenant). El `tenant_id`
se extrae del JWT en cada request — nunca del body ni de la URL.
Todo queryset base filtra por `tenant_id` antes de responder.

## Estructura de Apps

```
backend/
  core/          # Tenant model, TenantMiddleware, TenantManager, permissions, audit, validators
  accounts/      # User, PasswordResetToken, EmailConfirmationToken; auth + user management
  animals/       # Animal
  inventory/     # Supply, Tool
  production/    # ProductionBatch
  health/        # VaccineRecord
  dashboard/     # métricas agregadas (solo lectura, sin modelos propios)
  finance/       # resumen financiero (solo lectura, sin modelos propios)
  billing/       # LicenseCode, activación de planes
  notifications/ # Notification; señales pre_save/post_save/post_delete en todos los modelos operativos
  sync/          # POST /api/v1/sync/ — endpoint offline-first (push + pull bidireccional)
```

## Sync Offline-First

Los cinco modelos operativos (`Animal`, `Supply`, `Tool`, `ProductionBatch`, `VaccineRecord`)
heredan `core.models.SyncFieldsMixin` y exponen:

- `updated_at` (auto_now, indexado)
- `deleted_at` (soft-delete, indexado, NULL si activo)
- `version` (PositiveInteger, default 1, incrementado atómicamente con `F('version')+1` en cada `save()` que no sea un INSERT)

**Soft-delete**: `perform_destroy` ya no borra físicamente — setea `deleted_at = now()` y guarda.
Los querysets de los ViewSets aplican `.filter(deleted_at__isnull=True)` para ocultar registros borrados.
`Animal.code` y `ProductionBatch.batch_code` usan `UniqueConstraint` parcial con
`condition=Q(deleted_at__isnull=True)` para no bloquear re-creación tras un soft-delete.

**Endpoint** `POST /api/v1/sync/`:

```json
// Request
{
  "last_sync_at": "2026-05-01T10:00:00Z",
  "changes": [
    {"table": "animals", "operation": "INSERT|UPDATE|DELETE",
     "id": "<uuid>", "payload": {...}, "client_updated_at": "..."}
  ]
}

// Response
{
  "applied":         [{"table","id","operation","version","server_updated_at"}],
  "conflicts":       [{"table","id","reason","server_version"}],
  "server_changes":  [{"table","operation","id","payload","server_updated_at","version"}],
  "synced_at":       "...",
  "has_more":        false,
  "next_cursor":     "..."
}
```

Reglas:

- **Tenant**: siempre del JWT. Si un cambio apunta a una fila de otro tenant → **403** y se aborta el request completo.
- **Permisos por operación**: `INSERT`/`UPDATE` → `admin` u `operator`; `DELETE` → solo `admin`. Violaciones se reportan en `conflicts[]` con `reason="forbidden_role"`.
- **Last-write-wins**: si `client_updated_at < server.updated_at` → conflicto `server_wins_timestamp`, sin cambios; de lo contrario el cliente gana.
- **Pull**: devuelve hasta 500 filas con `updated_at > last_sync_at`. Soft-deleted aparece con `operation=DELETE`. `has_more=true` + `next_cursor` indican paginación.
- **Atomicidad**: outer `transaction.atomic()` con savepoint por fila (mirror de `bulk_import`). Una fila inválida no aborta el resto.

## Convenciones de Código

- Snake_case en Python
- Serializers en `serializers.py`, lógica en `services.py` — no en views
- ViewSets con routers DRF — no vistas function-based salvo excepción justificada
- Variables de entorno vía `.env` — ningún secreto en código
- UUIDs como PK en todos los modelos
- Migraciones siempre con nombre descriptivo

## Seguridad — Reglas Críticas

1. Ningún endpoint devuelve datos sin validar `tenant_id`
2. JWT requerido en todos los endpoints salvo los de `AllowAny`: `login`, `register`, `confirm-email`, `refresh`, `google`, `forgot-password`, `reset-password`, `waitlist`, `health-check`
3. Permisos por rol en cada ViewSet — `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly` en `core/permissions.py` ✅
4. Nunca exponer stack traces en respuestas de producción
5. HTTPS obligatorio — no aceptar HTTP en producción

## Restricciones del Agente

- No modificar modelos sin migración
- No eliminar campos existentes sin instrucción explícita
- No cambiar la estrategia de multitenancy
- No instalar dependencias sin agregarlas a `requirements.txt`
- No escribir lógica de negocio en views ni en serializers
- No crear endpoints que omitan el filtro de `tenant_id`
