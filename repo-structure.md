# repo-structure.md — Estructura del Repositorio

## Árbol Principal

```
backend/
  config/                  # settings, urls raíz, wsgi, asgi
    api_router.py          # DefaultRouter central con todos los ViewSets
    settings/
      base.py              # configuración común
      local.py             # override dev (DEBUG=True, sin HTTPS)
      production.py        # override prod (HTTPS, cookies seguras, DEBUG=False)
  core/                    # middleware TenantMiddleware, TenantQuerySet, TenantManager
  accounts/                # User, UserManager, JWT login/refresh
  animals/                 # Animal, AnimalViewSet
  inventory/               # Supply, Tool, SupplyViewSet, ToolViewSet
  production/              # ProductionBatch, batch_code auto-generado
  health/                  # VaccineRecord, alertas de vencimiento
  dashboard/               # DashboardView, métricas agregadas (solo lectura)
  requirements/
    base.txt               # dependencias comunes
    local.txt              # dependencias dev
  .env.example             # variables requeridas sin valores reales
  .dockerignore
  Dockerfile               # python:3.11-slim, instala requirements/local.txt
  docker-compose.yml       # servicios web + db para desarrollo con Docker
  manage.py
```

## Estructura Interna de Cada App

```
<app>/
  models.py
  serializers.py
  views.py
  services.py              # lógica de negocio (pendiente implementar)
  urls.py                  # router local (existente, no incluido en urls raíz)
  permissions.py           # permisos específicos (pendiente implementar)
  tests/
    test_api.py
    test_services.py
  migrations/
```

> Las apps actuales no tienen `services.py`, `permissions.py` ni `tests/` — estructuras a crear en siguientes iteraciones.

## Raíz del Repositorio

```
/
  backend/
  docker-compose.yml       # servicio db standalone (PostgreSQL, puerto 5432)
  .gitignore
  CLAUDE.md
  agents.md
  design.md
  repo-structure.md
```

## Reglas de Organización

- Lógica de negocio en `services.py` — nunca en `views.py` ni `serializers.py`
- Un archivo de tests por capa (`test_api.py`, `test_services.py`)
- Migraciones generadas con `makemigrations`; escritura manual solo cuando el detector interactivo bloquea CI (e.g. `auto_now_add` en tabla existente)
- Variables de entorno definidas en `backend/.env.example` — documentadas, sin valores reales

## Convenciones de Naming

| Elemento | Convención |
|---|---|
| Modelos Django | PascalCase (`ProductionBatch`) |
| Serializers | `<Model>Serializer` |
| ViewSets | `<Model>ViewSet` |
| Variables env | `SCREAMING_SNAKE_CASE` |
