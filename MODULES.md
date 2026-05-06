# MODULES.md — Especificación Funcional de Módulos

## Convenciones generales

- Todos los endpoints requieren `Authorization: Bearer <access>` salvo los de auth pública.
- `tenant_id` se extrae del JWT — nunca del body ni de la URL.
- Todo queryset base filtra por `tenant_id`.
- `branch_id` se acepta como query param opcional para filtrar por sede (`?branch=<uuid>`). **El backend debe verificar que `Branch.tenant_id` coincide con el `tenant_id` del JWT antes de filtrar — si no coincide, retornar `403`.** El `branch_id` nunca se trata como confiable por sí solo.
- Lógica de negocio en `services.py` — nunca en `views.py` ni `serializers.py`.

## Planes

| Plan | Sedes | Dashboard multifinca |
|---|---|---|
| Básico / Estándar | 1 sede (branch nullable) | ❌ |
| Enterprise | Múltiples sedes | ✅ |

El plan se verifica en el backend; los endpoints Enterprise devuelven `403` si el tenant no tiene el plan habilitado.

---

## Módulo: Auth (`accounts`)

| Método | URL | Auth | Descripción |
|---|---|---|---|
| POST | `/api/v1/auth/register/` | No | Crea Tenant + User (`is_active=False`), envía código 6 dígitos por SMTP |
| POST | `/api/v1/auth/confirm-email/` | No | Valida código, activa usuario, devuelve JWT |
| POST | `/api/v1/auth/login/` | No | Devuelve JWT con `tenant_id` y `role` en payload |
| POST | `/api/v1/auth/refresh/` | No | Refresca access token |
| POST | `/api/v1/auth/logout/` | Sí | Blacklistea refresh token |

**Pendiente:** OAuth (Google), reset de contraseña.

---

## Módulo: Animals (`animals`)

**Modelo:** `Animal`

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/animals/` | Cualquier rol | Lista animales del tenant |
| POST | `/api/v1/animals/` | `IsOperatorOrAbove` | Registra animal nuevo |
| GET | `/api/v1/animals/{id}/` | Cualquier rol | Detalle de animal |
| PUT/PATCH | `/api/v1/animals/{id}/` | `IsOperatorOrAbove` | Actualiza animal |
| DELETE | `/api/v1/animals/{id}/` | `IsAdminRole` | Elimina animal |

**health_status — actualización automática:**

Cuando se registra un `VaccineRecord` con `result=exitoso`, el servicio `health/services.py` evalúa si debe actualizar `Animal.health_status`:

| Estado actual | Condición adicional | Nuevo estado |
|---|---|---|
| `en_tratamiento` | vacuna exitosa | `sano` |
| `sano` | vacuna exitosa | sin cambio |
| `enfermo` | vacuna exitosa | sin cambio (requiere acción manual) |
| `cuarentena` | vacuna exitosa | sin cambio (requiere acción manual) |
| `fallecido` | — | sin cambio (no aplicar) |

La transición `en_tratamiento → sano` es la única automática. Las demás requieren actualización explícita del operador.

---

## Módulo: Inventory (`inventory`)

**Modelos:** `Supply`, `Tool`

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/supplies/` | Cualquier rol | Lista insumos del tenant |
| POST | `/api/v1/supplies/` | `IsOperatorOrAbove` | Crea insumo |
| GET | `/api/v1/supplies/{id}/` | Cualquier rol | Detalle de insumo |
| PUT/PATCH | `/api/v1/supplies/{id}/` | `IsOperatorOrAbove` | Actualiza insumo |
| DELETE | `/api/v1/supplies/{id}/` | `IsAdminRole` | Elimina insumo |
| GET | `/api/v1/tools/` | Cualquier rol | Lista herramientas |
| POST | `/api/v1/tools/` | `IsOperatorOrAbove` | Crea herramienta |
| PUT/PATCH | `/api/v1/tools/{id}/` | `IsOperatorOrAbove` | Actualiza herramienta |
| DELETE | `/api/v1/tools/{id}/` | `IsAdminRole` | Elimina herramienta |

**Alerta de stock bajo:** `Supply.is_low_stock` → `quantity < min_quantity`. El dashboard expone el conteo `supplies_low_stock`. Cuando el descuento automático desde `health` deja `quantity < min_quantity`, el dashboard refleja la alerta en el próximo request.

---

## Módulo: Health (`health`)

**Modelos:** `VaccineRecord`, `VaccineSchedule` *(nuevo)*

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/vaccine-records/` | Cualquier rol | Lista registros del tenant |
| POST | `/api/v1/vaccine-records/` | `IsOperatorOrAbove` | Registra vacuna (desencadena efectos secundarios) |
| GET | `/api/v1/vaccine-records/{id}/` | Cualquier rol | Detalle |
| PUT/PATCH | `/api/v1/vaccine-records/{id}/` | `IsOperatorOrAbove` | Actualiza registro |
| DELETE | `/api/v1/vaccine-records/{id}/` | `IsAdminRole` | Elimina registro |
| GET | `/api/v1/vaccine-schedules/` | Cualquier rol | Lista próximos refuerzos del tenant |

### Efectos secundarios al registrar una vacuna (`POST /api/v1/vaccine-records/`)

Los tres efectos se ejecutan dentro de una transacción atómica en `health/services.py`:

**1. Descuento de insumo vinculado**

- Si `VaccineRecord.supply_used` está presente, se descuenta `dose_quantity` de `Supply.quantity`.
- Si `Supply.quantity` resultante < `Supply.min_quantity` → se registra alerta (expuesta en dashboard como `supplies_low_stock`).
- Si stock insuficiente para aplicar la dosis, el servicio lanza `ValidationError` y aborta la transacción.

**2. Creación automática de VaccineSchedule**

- Si `VaccineRecord.expires_at` está presente, se crea un `VaccineSchedule` con `scheduled_date = expires_at`.
- El schedule queda en estado `pendiente` hasta que se registre el refuerzo o se cancele manualmente.
- `VaccineSchedule` aparece en el dashboard como alerta de próximo refuerzo.

**3. Actualización de health_status del animal**

- Si `result=exitoso` y `animal.health_status=en_tratamiento` → se actualiza a `sano`.
- Única transición automática (ver tabla en módulo Animals).

---

## Módulo: Production (`production`)

**Modelo:** `ProductionBatch`

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/production-batches/` | Cualquier rol | Lista lotes del tenant |
| POST | `/api/v1/production-batches/` | `IsOperatorOrAbove` | Crea lote (genera `batch_code` automático) |
| GET | `/api/v1/production-batches/{id}/` | Cualquier rol | Detalle de lote |
| PUT/PATCH | `/api/v1/production-batches/{id}/` | `IsOperatorOrAbove` | Actualiza lote |
| DELETE | `/api/v1/production-batches/{id}/` | `IsAdminRole` | Elimina lote |

`batch_code` se genera automáticamente: `{PREFIX}-{YYYY-MM-DD}-{NNN}` (prefijo por tipo de producto).

---

## Módulo: Dashboard (`dashboard`)

Endpoint de solo lectura. Agrega métricas del tenant.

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
  "upcoming_vaccine_schedules": 0,
  "production_this_month": {},
  "production_last_month": {}
}
```

`upcoming_vaccine_schedules` → count de `VaccineSchedule` con `scheduled_date` en los próximos 30 días y `status=pendiente`.

---

## Módulo: Dashboard Multifinca (`dashboard`) — Enterprise

Panel consolidado para tenants con múltiples sedes. Complementa el dashboard individual por sede — no lo reemplaza.

| Método | Ruta | Permisos | Disponibilidad |
|---|---|---|---|
| GET | `/api/v1/dashboard/multifinca/` | `IsAdminRole` | Solo plan Enterprise |

**Query params opcionales:**
- `?branch=<uuid>` — filtra métricas a una sede específica
- Sin parámetro — agrega todas las sedes activas del tenant

**Campos de respuesta:**

```json
{
  "branches": [
    {
      "branch_id": "uuid",
      "branch_name": "string",
      "animals_active": 0,
      "supplies_low_stock": 0,
      "vaccines_expired": 0,
      "upcoming_vaccine_schedules": 0,
      "production_this_month": {}
    }
  ],
  "totals": {
    "animals_active": 0,
    "supplies_low_stock": 0,
    "vaccines_expired": 0,
    "upcoming_vaccine_schedules": 0,
    "production_this_month": {}
  }
}
```

**Reglas:**
- Solo sedes con `active=True` aparecen en el resultado.
- `totals` agrega todas las sedes del tenant (o la sede filtrada si se pasa `?branch`).
- Si el tenant no es Enterprise, el endpoint devuelve `403 Forbidden`.
- Lógica de agregación en `dashboard/services.py` — función separada de `get_dashboard_metrics`.

---

## Funcionalidad Offline (PWA)

Disponible en todos los planes. La PWA opera sin conexión mediante Service Workers + IndexedDB. Los registros creados offline se almacenan localmente y se sincronizan automáticamente al recuperar señal.

### Soporte por módulo

| Módulo | Lectura offline | Escritura offline |
|---|---|---|
| Animals | ✅ | ✅ |
| Health | ✅ | ✅ |
| Inventory | ✅ | ✅ |
| Production | ✅ último estado conocido | ❌ |
| Dashboard | ✅ último estado conocido | ❌ |

### Implementación técnica

- **Service Workers:** interceptan requests de red. Si offline, sirven desde caché (lectura) o encolan en IndexedDB (escritura).
- **IndexedDB:** almacén local de datos sincronizados y cola de operaciones pendientes (`sync_queue`).
- **Background Sync API:** trigger automático de sincronización cuando se recupera conexión.

### Cola de sincronización

Cada operación offline se almacena en `sync_queue` (IndexedDB) con:

```json
{
  "id": "uuid-local",
  "module": "health",
  "method": "POST",
  "url": "/api/v1/vaccine-records/",
  "payload": {},
  "created_at_device": "2026-05-05T14:30:00Z",
  "status": "pending"
}
```

Al sincronizar, las operaciones se envían en orden por `created_at_device`.

### Estrategia de conflictos

**Last-write-wins con timestamp del dispositivo.**

- El payload incluye `created_at_device` (timestamp ISO del momento de creación en el dispositivo).
- El backend acepta el registro y lo procesa normalmente.
- Si hay conflicto de stock (insumo sin cantidad suficiente al sincronizar), el backend devuelve `400` por ese registro; la PWA lo marca como `failed` en la cola y notifica al usuario para resolución manual.
- Los efectos secundarios de health (descuento de insumo, creación de schedule, actualización de `health_status`) se ejecutan en el servidor al recibir la sincronización — no en el cliente offline.

### Restricciones

- La escritura offline en Inventory aplica a `Supply` y `Tool` (ajustes de stock, notas de condición).
- El stock visible en modo offline puede no reflejar consumos offline no sincronizados aún.
- Autenticación no opera offline: se requiere sesión activa previa (tokens en `IndexedDB` con expiración extendida).
- El dashboard multifinca no opera offline.
