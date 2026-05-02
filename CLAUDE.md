# CLAUDE.md — TerraCore Runtime Context

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.11+, Django, Django REST Framework |
| Base de datos | PostgreSQL (schema único) |
| Auth | JWT stateless (access + refresh token) |
| Proxy | Nginx |
| Containers | Docker, Docker Compose |

## Multitenancy

Cada modelo operativo tiene `tenant_id` (FK → Tenant). El `tenant_id`
se extrae del JWT en cada request — nunca del body ni de la URL.
Todo queryset base filtra por `tenant_id` antes de responder.

## Estructura de Apps

```
backend/
  core/        # config base, middleware, base querysets
  accounts/    # usuarios, roles, JWT
  animals/     # registro de animales
  inventory/   # insumos y herramientas
  production/  # lotes de producción
  health/      # vacunas y salud animal
  dashboard/   # métricas agregadas (solo lectura)
```

## Convenciones de Código

- Snake_case en Python
- Serializers en `serializers.py`, lógica en `services.py` — no en views
- ViewSets con routers DRF — no vistas function-based salvo excepción justificada
- Variables de entorno vía `.env` — ningún secreto en código
- UUIDs como PK en todos los modelos
- Migraciones siempre con nombre descriptivo

## Seguridad — Reglas Críticas

1. Ningún endpoint devuelve datos sin validar `tenant_id`
<<<<<<< HEAD
2. JWT requerido en todos los endpoints salvo `/auth/login/` y `/auth/refresh/`
3. Permisos por rol en cada ViewSet (`IsAdmin`, `IsOperator`, `IsReadOnly`)
=======
2. JWT requerido en todos los endpoints salvo `/api/v1/auth/login/` y `/api/v1/auth/refresh/` (tienen `AllowAny`)
3. Permisos por rol en cada ViewSet — clases `IsAdmin`, `IsOperator`, `IsReadOnly` pendientes de implementar
>>>>>>> features/F0.1
4. Nunca exponer stack traces en respuestas de producción
5. HTTPS obligatorio — no aceptar HTTP en producción

## Restricciones del Agente

- No modificar modelos sin migración
- No eliminar campos existentes sin instrucción explícita
- No cambiar la estrategia de multitenancy
- No instalar dependencias sin agregarlas a `requirements.txt`
- No escribir lógica de negocio en views ni en serializers
- No crear endpoints que omitan el filtro de `tenant_id`
