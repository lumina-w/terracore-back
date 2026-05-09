# MODULES.md — Especificación Funcional de Módulos

## Convenciones generales

- Todos los endpoints requieren `Authorization: Bearer <access>` salvo los de auth pública.
- `tenant_id` se extrae del JWT — nunca del body ni de la URL.
- Todo queryset base filtra por `tenant_id`.
- Lógica de negocio en `services.py` — nunca en `views.py` ni `serializers.py`.

## Planes

| Plan | Activación |
|---|---|
| Semilla | Default sin código; trial 30 días |
| Profesional | Requiere `LicenseCode` con `plan='profesional'` |
| Enterprise | Requiere `LicenseCode` con `plan='enterprise'` |

`Tenant.plan` ∈ `['semilla', 'profesional', 'enterprise']`. `Tenant.trial_ends_at` — presente durante trial; `null` con licencia activa.

---

## Módulo: Auth (`accounts`)

### Endpoints públicos

| Método | URL | Descripción |
|---|---|---|
| POST | `/api/v1/auth/register/` | Crea Tenant + User (`is_active=False`); acepta `license_code` opcional; inicia trial 30 días si no hay código |
| POST | `/api/v1/auth/confirm-email/` | Valida código 6 dígitos, activa usuario, devuelve JWT |
| POST | `/api/v1/auth/login/` | Devuelve JWT con `tenant_id` y `role` en payload |
| POST | `/api/v1/auth/refresh/` | Refresca access token |
| POST | `/api/v1/auth/google/` | OAuth Google — crea tenant + usuario si no existe |
| POST | `/api/v1/auth/forgot-password/` | Envía token reset por email (responde igual si email no existe) |
| POST | `/api/v1/auth/reset-password/` | Cambia contraseña con token válido (expira 1 hora) |

### Endpoints autenticados

| Método | URL | Permisos | Descripción |
|---|---|---|---|
| POST | `/api/v1/auth/logout/` | Autenticado | Blacklistea refresh token |
| GET | `/api/v1/auth/users/` | Autenticado | Lista usuarios del tenant |
| POST | `/api/v1/auth/users/` | `IsAdminRole` | Crea usuario + envía email de set-password |
| GET | `/api/v1/auth/users/me/` | Autenticado | Perfil propio |
| PATCH | `/api/v1/auth/users/me/` | Autenticado | Edita perfil propio (no puede cambiar `role`, `is_active`, `code`) |
| POST | `/api/v1/auth/users/me/change-password/` | Autenticado | Cambio de contraseña con verificación de actual |
| PATCH | `/api/v1/auth/users/<uuid>/` | `IsAdminRole` | Edita usuario del tenant |
| DELETE | `/api/v1/auth/users/<uuid>/` | `IsAdminRole` | Elimina usuario del tenant |
| POST | `/api/v1/auth/users/<uuid>/reset-password/` | `IsAdminRole` | Reenvía email de reset al usuario |

---

## Módulo: Billing (`billing`)

| Método | URL | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/billing/status/` | Autenticado | Estado del plan: `plan`, `is_trial`, `trial_ends_at`, `trial_expired`, `days_remaining`, `active` |
| POST | `/api/v1/billing/activate/` | Autenticado (admin-check interno) | Activa licencia con `license_code`; actualiza `Tenant.plan` y limpia `trial_ends_at` |

Generación de códigos: desde Django Admin (`/lw-console/`) → `LicenseCodeAdmin` → acciones `generate_semilla` / `generate_profesional` / `generate_enterprise`.

---

## Módulo: Animals (`animals`)

**Modelo:** `Animal`

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/animals/` | Cualquier rol | Lista animales del tenant; filtros: `?type=`, `?health_status=`, `?new_month=true`, `?exclude_dead=true` |
| POST | `/api/v1/animals/` | `IsOperatorOrAbove` | Registra animal nuevo |
| GET | `/api/v1/animals/{id}/` | Cualquier rol | Detalle de animal |
| PUT/PATCH | `/api/v1/animals/{id}/` | `IsOperatorOrAbove` | Actualiza animal |
| DELETE | `/api/v1/animals/{id}/` | `IsAdminRole` | Elimina animal |
| POST | `/api/v1/animals/import/` | `IsOperatorOrAbove` | Importación masiva; body: `{records: [...]}` |

**`health_status` — solo actualización manual.** No hay transiciones automáticas implementadas actualmente.

---

## Módulo: Inventory (`inventory`)

**Modelos:** `Supply`, `Tool`

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/inventory/supplies/` | Cualquier rol | Lista insumos; filtro: `?low_stock=true` |
| POST | `/api/v1/inventory/supplies/` | `IsOperatorOrAbove` | Crea insumo |
| GET | `/api/v1/inventory/supplies/{id}/` | Cualquier rol | Detalle |
| PUT/PATCH | `/api/v1/inventory/supplies/{id}/` | `IsOperatorOrAbove` | Actualiza |
| DELETE | `/api/v1/inventory/supplies/{id}/` | `IsAdminRole` | Elimina |
| POST | `/api/v1/inventory/supplies/import/` | `IsOperatorOrAbove` | Importación masiva |
| GET | `/api/v1/inventory/tools/` | Cualquier rol | Lista herramientas |
| POST | `/api/v1/inventory/tools/` | `IsOperatorOrAbove` | Crea herramienta |
| GET | `/api/v1/inventory/tools/{id}/` | Cualquier rol | Detalle |
| PUT/PATCH | `/api/v1/inventory/tools/{id}/` | `IsOperatorOrAbove` | Actualiza |
| DELETE | `/api/v1/inventory/tools/{id}/` | `IsAdminRole` | Elimina |
| POST | `/api/v1/inventory/tools/import/` | `IsOperatorOrAbove` | Importación masiva |

**Alerta de stock bajo:** `Supply.is_low_stock` → `quantity < min_quantity`. El dashboard expone el conteo `supplies_low_stock`.

---

## Módulo: Health (`health`)

**Modelo:** `VaccineRecord`

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/health/vaccines/` | Cualquier rol | Lista registros; filtros: `?expired=true`, `?due_soon=true`, `?animal_id=<uuid>` |
| POST | `/api/v1/health/vaccines/` | `IsOperatorOrAbove` | Registra vacuna |
| GET | `/api/v1/health/vaccines/{id}/` | Cualquier rol | Detalle |
| PUT/PATCH | `/api/v1/health/vaccines/{id}/` | `IsOperatorOrAbove` | Actualiza |
| DELETE | `/api/v1/health/vaccines/{id}/` | `IsAdminRole` | Elimina |
| POST | `/api/v1/health/vaccines/import/` | `IsOperatorOrAbove` | Importación masiva |

El serializer valida que `animal.tenant_id` coincida con el tenant autenticado.

---

## Módulo: Production (`production`)

**Modelo:** `ProductionBatch`

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/production/batches/` | Cualquier rol | Lista lotes; filtros: `?product_type=`, `?date__gte=`, `?date__lte=` |
| POST | `/api/v1/production/batches/` | `IsOperatorOrAbove` | Crea lote (genera `batch_code` automático) |
| GET | `/api/v1/production/batches/{id}/` | Cualquier rol | Detalle |
| PUT/PATCH | `/api/v1/production/batches/{id}/` | `IsOperatorOrAbove` | Actualiza |
| DELETE | `/api/v1/production/batches/{id}/` | `IsAdminRole` | Elimina |
| POST | `/api/v1/production/batches/import/` | `IsOperatorOrAbove` | Importación masiva |

`batch_code` — formato `{PREFIX}-{YYYY-MM-DD}-{NNN}`.

---

## Módulo: Finance (`finance`)

Endpoint de solo lectura. Agrega datos financieros del tenant sin modelos propios.

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/finance/summary/` | Autenticado | Resumen financiero del mes actual |

**Campos de respuesta:**

```json
{
  "mes": "mayo 2026",
  "ingresos_mes": "0.00",
  "ingresos_detalle": {},
  "gastos_salud_mes": "0.00",
  "utilidad_estimada": "0.00",
  "valor_inventario": "0.00",
  "valor_herramientas": "0.00",
  "valor_hato": "0.00"
}
```

- `ingresos_mes`: suma de `batch.quantity × batch.sale_price` para lotes del mes
- `gastos_salud_mes`: suma de `vaccine.treatment_cost` del mes
- `valor_inventario`: suma de `supply.quantity × supply.unit_cost` (todo el inventario)
- `valor_herramientas`: suma de `tool.purchase_cost`
- `valor_hato`: suma de `animal.purchase_price`

---

## Módulo: Notifications (`notifications`)

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/notifications/` | Autenticado | Lista notificaciones del usuario; `{count (unread), notifications}`; por defecto últimas 15; `?all=true` devuelve todas |
| POST | `/api/v1/notifications/read/` | Autenticado | Marca como leídas; body `{ids: [...]}` o vacío (marca todas las no leídas) |

**Generación automática:** señales `post_save`/`post_delete` en Animal, Supply, Tool, ProductionBatch, VaccineRecord crean notificaciones para todos los `admin` del tenant. La señal `post_save` de Supply también dispara `stock_low` si `quantity <= min_quantity`.

**Tipos de notificación:** `animal_created`, `animal_updated`, `animal_deleted`, `supply_created`, `supply_updated`, `supply_deleted`, `tool_created`, `tool_updated`, `tool_deleted`, `batch_created`, `batch_updated`, `batch_deleted`, `vaccine_created`, `vaccine_updated`, `vaccine_deleted`, `stock_low`, `csv_import_request`, `csv_import_approved`, `csv_import_rejected`.

---

## Módulo: Dashboard (`dashboard`)

Endpoint de solo lectura. Agrega métricas del tenant — mismo resultado para todos los planes.

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/dashboard/` | Cualquier rol | Métricas agregadas del tenant |

**Campos de respuesta:**

```json
{
  "animals_active": 0,
  "animals_this_month": 0,
  "supplies_low_stock": 0,
  "vaccines_expired": 0,
  "vaccines_due_soon": 0,
  "production_this_month": {},
  "production_last_month": {}
}
```

---

## Waitlist

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| POST | `/api/v1/waitlist/` | No | Agrega email a lista Brevo |

Request: `{ "email": "..." }`. Variables requeridas: `BREVO_API_KEY`, `BREVO_LIST_ID`. Implementado en `config/urls.py`.

---

## Features no implementados

Los siguientes features están documentados como objetivo pero **no existen en el código actual**:

- Stock movement system (`InsumoMovimiento`) — entradas/salidas con historial, no implementado
- Dashboard diferenciado por plan — el endpoint es idéntico para todos los planes
- Dashboard multifinca — no existe endpoint
- Trazabilidad `/timeline/` y `/trace/` — no existen en ningún ViewSet
- Endpoint "por animal" con resumen de vacunas
- Filtros de texto libre en vacunas (`vaccine_name`, `responsible`, animal `name`/`code`)
- VaccineSchedule — modelo no creado
- Descuento automático de insumo al registrar vacuna — no implementado
- API externa con API key — no implementada
- Funcionalidad offline/PWA — backend no involucrado
