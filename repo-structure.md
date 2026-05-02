# repo-structure.md — Estructura del Repositorio

## Árbol Principal

```
backend/
  config/                  # settings, urls raíz, wsgi, asgi
<<<<<<< HEAD
    settings/
      base.py              # configuración común
      development.py       # overrides dev
      production.py        # overrides prod
  core/                    # middleware, base querysets, mixins de tenant
  accounts/                # modelos User/Tenant, auth JWT, permisos
  animals/                 # app de animales
  inventory/               # app de insumos y herramientas
  production/              # app de lotes de producción
  health/                  # app de salud animal y vacunas
  dashboard/               # endpoints de métricas agregadas (solo lectura)
  requirements/
    base.txt               # dependencias comunes
    development.txt        # dependencias dev
    production.txt         # dependencias prod
=======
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
>>>>>>> features/F0.1
  manage.py
```

## Estructura Interna de Cada App

```
<app>/
  models.py
  serializers.py
  views.py
<<<<<<< HEAD
  services.py              # lógica de negocio
  urls.py
  permissions.py           # permisos específicos de la app
=======
  services.py              # lógica de negocio (pendiente implementar)
  urls.py                  # router local (existente, no incluido en urls raíz)
  permissions.py           # permisos específicos (pendiente implementar)
>>>>>>> features/F0.1
  tests/
    test_api.py
    test_services.py
  migrations/
```

<<<<<<< HEAD
=======
> Las apps actuales no tienen `services.py`, `permissions.py` ni `tests/` — estructuras a crear en siguientes iteraciones.

>>>>>>> features/F0.1
## Raíz del Repositorio

```
/
  backend/
<<<<<<< HEAD
  nginx/
    nginx.conf
  docker-compose.yml
  docker-compose.prod.yml
  .env.example             # variables requeridas sin valores reales
=======
  docker-compose.yml       # servicio db standalone (PostgreSQL, puerto 5432)
>>>>>>> features/F0.1
  .gitignore
  CLAUDE.md
  agents.md
  design.md
  repo-structure.md
<<<<<<< HEAD
  PRODUCT.md
  SYSTEM_OVERVIEW.md
  MODULES.md
  DATA_MODEL.md
  BUSINESS_MODEL.md
=======
>>>>>>> features/F0.1
```

## Reglas de Organización

- Lógica de negocio en `services.py` — nunca en `views.py` ni `serializers.py`
- Un archivo de tests por capa (`test_api.py`, `test_services.py`)
<<<<<<< HEAD
- Migraciones solo generadas con `makemigrations` — nunca escritas a mano
- Variables de entorno definidas en `.env.example` — documentadas, sin valores reales
=======
- Migraciones generadas con `makemigrations`; escritura manual solo cuando el detector interactivo bloquea CI (e.g. `auto_now_add` en tabla existente)
- Variables de entorno definidas en `backend/.env.example` — documentadas, sin valores reales
>>>>>>> features/F0.1

## Convenciones de Naming

| Elemento | Convención |
|---|---|
| Modelos Django | PascalCase (`ProductionBatch`) |
| Serializers | `<Model>Serializer` |
| ViewSets | `<Model>ViewSet` |
<<<<<<< HEAD
| Services | `<dominio>_service.py` |
=======
>>>>>>> features/F0.1
| Variables env | `SCREAMING_SNAKE_CASE` |
