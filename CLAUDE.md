# CLAUDE.md — TerraCore Runtime Context

## Deploy

✅ Backend en producción: **https://terracoreapp.co** (Hostinger VPS, IP `77.37.49.224`)

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.14, Django 6.0, Django REST Framework 3.17 |
| Base de datos | PostgreSQL 16 (Docker, sin puerto expuesto en prod) |
| Auth | JWT stateless (access + refresh token) — `djangorestframework-simplejwt` |
| Email | SMTP Gmail |
| OAuth | Google OAuth (access_token → tokeninfo: valida `aud` y `email_verified`) |
| Proxy | Nginx (SSL, rate limiting, restricción de red del admin) |
| Tareas asíncronas | Celery 5.6 con Redis 7 (broker y result backend) |
| Scheduler | Celery Beat (`django_celery_beat`, tareas de billing) + `django-apscheduler` (`manage.py runscheduler`) |
| Containers | Docker, Docker Compose |
| CI/CD | GitHub Actions (pytest + pip-audit + deploy SSH a Hostinger) |

## Multitenancy

Cada modelo operativo tiene `tenant_id` (FK → Tenant). El `tenant_id`
se extrae del JWT en cada request — nunca del body ni de la URL.
Todo queryset base filtra por `tenant_id` antes de responder.

## Tipo de operación

`Tenant.operation_type` (`ganadera` / `agricola` / `mixta`, default `mixta`) dice
qué produce el cliente y con eso qué módulos le corresponden: una operación
ganadera no ve Cultivos y una agrícola no ve Animales. Se lee en
`GET /api/v1/billing/status/` y solo un admin lo cambia con `PATCH` en esa misma
ruta.

Es una decisión de presentación, no un permiso: el backend no bloquea endpoints
por tipo de operación. Quien decide el acceso sigue siendo el plan y el rol.

## Estructura de Apps

```
backend/
  core/          # Tenant model, TenantMiddleware, TenantManager, permissions, audit, validators
  accounts/      # User, PasswordResetToken, EmailConfirmationToken; auth + user management
  animals/       # Animal
  crops/         # Crop; mismo patrón que animals/ (código único por tenant, borrado suave, import CSV)
  inventory/     # Supply, Tool
  production/    # ProductionBatch (filtro ?category_group=ganaderia|cultivos; FK opcional a Crop)
  health/        # VaccineRecord (+ Vacuna/RegistroVacunacion/DosisVacunacion: deprecados, sin ruta en el router, modelos y tablas intactos)
  dashboard/     # métricas agregadas (solo lectura, sin modelos propios)
  finance/       # FinancialStatement, LoteCost, LossRecord, Supplier, Purchase, PurchaseItem; CRUD por plan
  facilities/    # Facility, UserFacilityPermission (autoriza: recorta todo listado con sede); tope por plan
  billing/       # Tenant (billing_status, cancelación programada 30 días), PaymentMethod, Payment; webhook Wompi
  notifications/ # Notification; señales post_save/post_delete en todos los modelos operativos
  exports/       # flujo request/approve/reject/consume de exportación CSV, gated por plan
  sync/          # sincronización offline
  console/       # panel interno de solo lectura (ops)
```

## Convenciones de Código

- Snake_case en Python
- Serializers en `serializers.py`, lógica en `services.py` — no en views
- ViewSets con routers DRF — no vistas function-based salvo excepción justificada
- Variables de entorno vía `.env` — ningún secreto en código
- UUIDs como PK en todos los modelos
- Migraciones siempre con nombre descriptivo

## Contrato de Errores — Reglas Críticas

Handler global: `core/exception_handler.py` (registrado en `REST_FRAMEWORK["EXCEPTION_HANDLER"]`).
Documentación completa del contrato: `docs/API.md § Response Format`.

**Clave raíz siempre `detail` (string):**
```python
# ✅
raise ValidationError({"detail": "El insumo no existe en tu inventario."})
return Response({"detail": "Mensaje claro."}, status=400)
# ❌
raise ValidationError({"error": "..."})           # clave "error"
return Response({"errors": {"detail": "..."}})    # anidado
```

**Errores de campo via `raise ValidationError({campo: msg})`** — el handler los convierte a `{"detail": "...", "errors": {campo: [msg]}}` automáticamente.

**Contexto adicional al mismo nivel que `detail`** (no anidado):
```python
return Response({"detail": "Stock insuficiente.", "available": 5.0, "requested": 10.0}, status=400)
```

**Mensajes: español, segunda persona singular (tú):**
- ✅ "tienes", "debes", "inicia", "revisa"
- ❌ "tenés", "debés", "iniciá", "revisá"

**`logger.exception` obligatorio** en todo `except` que no re-lance la excepción.

## Seguridad — Reglas Críticas

1. Ningún endpoint devuelve datos sin validar `tenant_id`
2. JWT requerido en todos los endpoints salvo los de `AllowAny`: `login`, `register`, `confirm-email`, `refresh`, `google`, `forgot-password`, `reset-password`, `waitlist`, `health-check`
3. Permisos por rol en cada ViewSet — `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly` en `core/permissions.py` ✅
4. Nunca exponer stack traces en respuestas de producción
5. HTTPS obligatorio — no aceptar HTTP en producción
6. FK escribibles hacia modelos con tenant: usar `TenantScopedPrimaryKeyRelatedField`
   (`core/fields.py`), no `PrimaryKeyRelatedField` con `.objects.all()`
7. Endpoint público nuevo: `throttle_scope` obligatorio, y no revelar si un
   email, documento o NIT ya existe más allá de lo imprescindible
8. CORS lo define solo `CORS_ALLOWED_ORIGINS` en Django. Nginx no toca CORS
9. El admin (`/lw-console/`) y el panel (`/console/`) no salen a internet:
   están restringidos por red en nginx y se alcanzan por túnel SSH
10. Las comprobaciones de seguridad fallan cerrado: sin tenant o sin la
    variable de entorno correspondiente se rechaza, no se deja pasar
11. Listado nuevo sobre un modelo con `facility`: pasa por
    `facilities.services.scope_to_permitted_facilities(qs, user)` además del
    filtro de tenant. Sin él, un usuario acotado a una sede ve todas

## Restricciones del Agente

- No modificar modelos sin migración
- No eliminar campos existentes sin instrucción explícita
- No cambiar la estrategia de multitenancy
- No instalar dependencias sin agregarlas a `backend/requirements/base.txt` (único manifiesto; `local.txt` solo hace `-r base.txt`)
- No escribir lógica de negocio en views ni en serializers
- No crear endpoints que omitan el filtro de `tenant_id`
