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
feat(animals): add health_status filter to list endpoint
fix(inventory): enforce tenant_id on supply queryset
chore(db): migration for vaccine_record expires_at field
```

## Naming de Branches

```
feat/<scope>-<descripción-corta>
fix/<scope>-<descripción-corta>
chore/<descripción-corta>
```

Ejemplos:
```
feat/animals-health-filter
fix/inventory-tenant-leak
chore/docker-env-cleanup
```

## QA Mínima Antes de Commit

<<<<<<< HEAD
=======
- [ ] `python manage.py check` — sin issues
- [ ] `DJANGO_SETTINGS_MODULE=config.settings.production python manage.py check --deploy` — sin issues (W009 permitido si SECRET_KEY es dev)
- [ ] `python manage.py makemigrations --check` — No changes detected
>>>>>>> features/F0.1
- [ ] El endpoint devuelve 401 sin token
- [ ] El endpoint no devuelve datos de otro tenant
- [ ] El serializer no expone campos sensibles (`password_hash`, `tenant_id` interno)
- [ ] No hay `print()` en código commiteado

## Testing

- Cada endpoint nuevo requiere al menos 1 test de autenticación y 1 de aislamiento de tenant
- Usar `pytest` con `pytest-django`
- Fixtures en `conftest.py` del módulo correspondiente
- No mockear `tenant_id` — usar usuarios reales de test con tenants distintos

## Reportar Bloqueadores

Formato:
```
BLOQUEADO: <descripción de la tarea>
RAZÓN: <qué falta o qué es ambiguo>
NECESITO: <decisión o dato específico>
```
