# repo-structure.md — Estructura del Repositorio

## Árbol Principal

```
backend/
  config/                  # settings, urls raíz, wsgi, asgi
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
  manage.py
```

## Estructura Interna de Cada App

```
<app>/
  models.py
  serializers.py
  views.py
  services.py              # lógica de negocio
  urls.py
  permissions.py           # permisos específicos de la app
  tests/
    test_api.py
    test_services.py
  migrations/
```

## Raíz del Repositorio

```
/
  backend/
  nginx/
    nginx.conf
  docker-compose.yml
  docker-compose.prod.yml
  .env.example             # variables requeridas sin valores reales
  .gitignore
  CLAUDE.md
  agents.md
  design.md
  repo-structure.md
  PRODUCT.md
  SYSTEM_OVERVIEW.md
  MODULES.md
  DATA_MODEL.md
  BUSINESS_MODEL.md
```

## Reglas de Organización

- Lógica de negocio en `services.py` — nunca en `views.py` ni `serializers.py`
- Un archivo de tests por capa (`test_api.py`, `test_services.py`)
- Migraciones solo generadas con `makemigrations` — nunca escritas a mano
- Variables de entorno definidas en `.env.example` — documentadas, sin valores reales

## Convenciones de Naming

| Elemento | Convención |
|---|---|
| Modelos Django | PascalCase (`ProductionBatch`) |
| Serializers | `<Model>Serializer` |
| ViewSets | `<Model>ViewSet` |
| Services | `<dominio>_service.py` |
| Variables env | `SCREAMING_SNAKE_CASE` |
