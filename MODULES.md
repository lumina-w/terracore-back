# MODULES.md — Especificación Funcional de Módulos

## Convenciones generales

- Todos los endpoints requieren `Authorization: Bearer <access>` salvo los de auth pública.
- `tenant_id` se extrae del JWT — nunca del body ni de la URL.
- Todo queryset base filtra por `tenant_id`.
- `branch_id` se acepta como query param opcional para filtrar por sede (`?branch=<uuid>`). **El backend debe verificar que `Branch.tenant_id` coincide con el `tenant_id` del JWT antes de filtrar — si no coincide, retornar `403`.** El `branch_id` nunca se trata como confiable por sí solo.
- Lógica de negocio en `services.py` — nunca en `views.py` ni `serializers.py`.

## Planes

| Plan | Sedes | Dashboard multifinca | Trazabilidad | API externa |
|---|---|---|---|---|
| Semilla | 1 sede (branch nullable) | ❌ | Básica | ❌ |
| Profesional | 1 sede (branch nullable) | ❌ | Básica | ❌ |
| Enterprise | Múltiples sedes | ✅ | Completa | ✅ |

El plan se verifica en el backend; los endpoints de plan superior devuelven `403` si el tenant no tiene el plan habilitado.

`Tenant.plan` ∈ `['semilla', 'profesional', 'enterprise']`.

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

---

## Importación Masiva (todos los planes)

Permite cargar registros en bulk desde archivos Excel (`.xlsx`) o CSV. Fase 1 cubre Animals, Supplies y Tools.

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/import/template/{module}/` | `IsOperatorOrAbove` | Descarga plantilla con columnas predefinidas |
| POST | `/api/v1/import/{module}/` | `IsOperatorOrAbove` | Sube archivo y ejecuta importación |

`{module}` ∈ `['animals', 'supplies', 'tools']`

### Flujo

1. Cliente sube archivo (multipart/form-data, campo `file`).
2. Backend valida formato y columnas obligatorias antes de procesar.
3. Procesa filas en bulk; las válidas se crean, las inválidas se reportan.
4. Los errores por fila **no bloquean** el lote completo.
5. Respuesta incluye reporte completo.

### Respuesta

```json
{
  "created": 45,
  "failed": 3,
  "errors": [
    { "row": 12, "field": "birth_date", "message": "Formato inválido. Use YYYY-MM-DD." },
    { "row": 17, "field": "species",    "message": "Valor requerido." },
    { "row": 31, "field": "quantity",   "message": "Debe ser número positivo." }
  ]
}
```

### Reglas de implementación

- Lógica en `{module}/services.py` → función `bulk_import_{module}(rows, tenant_id)`.
- Cada fila se valida con el serializer correspondiente en modo `many=False`; los errores se acumulan.
- Creación final con `Model.objects.bulk_create(valid_objects, ignore_conflicts=False)` dentro de transacción.
- Plantillas sirven como archivo estático o se generan en tiempo real con `openpyxl`.
- Dependencia: `openpyxl` y `unicodecsv` → agregar a `requirements.txt`.

---

## Dashboard — Diferenciación por Plan

El endpoint `/api/v1/dashboard/` ajusta campos según `tenant.plan`.

### Semilla — 6 métricas base

```json
{
  "animals_active": 0,
  "animals_this_month": 0,
  "supplies_low_stock": 0,
  "vaccines_expired": 0,
  "upcoming_vaccine_schedules": 0,
  "estimated_revenue_this_month": 0
}
```

### Profesional — todo Semilla + analítica

```json
{
  "animals_active": 0,
  "animals_this_month": 0,
  "supplies_low_stock": 0,
  "vaccines_expired": 0,
  "upcoming_vaccine_schedules": 0,
  "estimated_revenue_this_month": 0,
  "production_trend": [{ "month": "YYYY-MM", "total": 0 }],
  "production_comparison": { "this_month": 0, "last_month": 0, "diff_pct": 0 },
  "cost_per_batch": [{ "batch_id": "uuid", "cost": 0 }],
  "supply_consumption_period": [{ "supply_id": "uuid", "name": "", "consumed": 0 }]
}
```

### Enterprise — todo Profesional + multifinca + widgets configurables

Agrega los campos de Profesional más:

```json
{
  "multifinca_summary": { "branches": [], "totals": {} },
  "custom_widgets": [{ "widget_id": "uuid", "type": "", "config": {} }]
}
```

`custom_widgets` son configurables por usuario (`UserDashboardWidget` model, FK → User).

### Reglas de implementación

- `dashboard/services.py` → función `get_dashboard_metrics(tenant)` que retorna dict según `tenant.plan`.
- Campos de plan superior ausentes en la respuesta si el tenant no tiene ese plan — no retornar `null`, simplemente omitir.

---

## Trazabilidad

Registro cronológico de eventos por animal.

| Método | Ruta | Permisos | Disponibilidad |
|---|---|---|---|
| GET | `/api/v1/animals/{id}/timeline/` | Cualquier rol | Semilla + Profesional + Enterprise |
| GET | `/api/v1/animals/{id}/trace/` | Cualquier rol | Solo Enterprise |

### Básica (Semilla + Profesional) — `/timeline/`

Lista cronológica de eventos del animal:

```json
{
  "animal_id": "uuid",
  "events": [
    {
      "date": "2026-05-01",
      "type": "vaccine",
      "description": "Vacuna FMD aplicada",
      "operator": "Juan Pérez"
    }
  ]
}
```

Tipos de evento: `vaccine`, `movement`, `production`, `status_change`.

### Completa (Enterprise) — `/trace/`

Cadena desde animal hasta producto final. Compatible con requisitos GlobalG.A.P.

```json
{
  "animal_id": "uuid",
  "chain": [
    {
      "date": "2026-04-01",
      "type": "batch_entry",
      "batch_id": "uuid",
      "batch_code": "BOVINO-2026-04-01-001",
      "operator": "Juan Pérez",
      "supplies_used": [{ "supply_id": "uuid", "name": "Vitamina B12", "dose": 2.5 }]
    }
  ]
}
```

### Reglas de implementación

- Lógica en `animals/services.py` → `get_animal_timeline(animal_id, tenant_id)` y `get_animal_trace(animal_id, tenant_id)`.
- `/trace/` devuelve `403` si `tenant.plan != 'enterprise'`.
- Eventos de timeline se construyen consultando `VaccineRecord`, `ProductionBatch`, `Animal` (historial de `health_status`).

---

## SLA por Plan

| Plan | Tipo de soporte | Tiempo de respuesta | Disponibilidad garantizada | Penalidades |
|---|---|---|---|---|
| Semilla | Best effort | Sin garantía | Sin garantía | No aplica |
| Profesional | Best effort | Sin garantía | Sin garantía | No aplica |
| Enterprise | Contractual | ≤ 2 h | 99.9 % mensual | Definidas en contrato |

- El SLA de Enterprise se formaliza en contrato bilateral — no en el sistema.
- El backend no implementa lógica de SLA; es contexto comercial y contractual.

---

## API Externa (Solo Enterprise)

Acceso programático a endpoints seleccionados, con autenticación por API key y rate limiting por tenant.

| Método | Ruta | Permisos | Descripción |
|---|---|---|---|
| GET | `/api/v1/animals/` | API key Enterprise | Lectura de animales |
| GET | `/api/v1/production-batches/` | API key Enterprise | Lectura de lotes |
| GET | `/api/v1/dashboard/` | API key Enterprise | Métricas del tenant |

Endpoints elegibles para API externa se definen en contrato — no todos los endpoints del sistema son accesibles.

### Autenticación

Header: `X-API-Key: <key>`

`APIKey` model (FK → Tenant, `plan='enterprise'`):

| Campo | Tipo | Descripción |
|---|---|---|
| `key` | `CharField` unique | Hash SHA-256 del token |
| `tenant` | FK → Tenant | Propietario |
| `is_active` | `BooleanField` | Permite revocar sin borrar |
| `created_at` | `DateTimeField` | |
| `last_used_at` | `DateTimeField` nullable | |

### Rate Limiting

- Límite por tenant Enterprise — valor configurable en `settings.py` vía `ENTERPRISE_API_RATE_LIMIT` (default: 1000 req/día).
- Implementar con `django-ratelimit` o middleware propio en `core/middleware.py`.
- Al superar el límite: `429 Too Many Requests`.

### Reglas de implementación

- Middleware `core/middleware.py` → `APIKeyMiddleware`: extrae `X-API-Key`, valida contra `APIKey` table, verifica `tenant.plan == 'enterprise'`.
- Si no hay API key o el plan no es Enterprise: `401` o `403` respectivamente.
- Variables de entorno: ninguna adicional — la key se gestiona en base de datos.

---

## Waitlist — Planes Próximamente

Planes Profesional y Enterprise muestran badge **"Próximamente"** en el frontend. El botón "Notifícame" captura el email del interesado y lo agrega a la lista en Brevo.

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| POST | `/api/v1/waitlist/` | No | Agrega email a lista Brevo |

### Request

```json
{ "email": "usuario@ejemplo.com", "plan": "profesional" }
```

`plan` ∈ `['profesional', 'enterprise']`

### Flujo

1. Validar email formato.
2. Llamar API Brevo: `POST https://api.brevo.com/v3/contacts` con `listIds: [BREVO_LIST_ID]`.
3. Si Brevo responde `201` o `204` (contacto ya existe): retornar `200 { "status": "subscribed" }`.
4. Si Brevo falla: retornar `502 { "error": "No se pudo registrar el email. Intente de nuevo." }` — no exponer detalles del error de Brevo.

### Variables de entorno requeridas

| Variable | Descripción |
|---|---|
| `BREVO_API_KEY` | API key de Brevo (cuenta TerraCore) |
| `BREVO_LIST_ID` | ID numérico de la lista "Waitlist TerraCore" en Brevo |

### Reglas de implementación

- Lógica en `accounts/services.py` → función `add_to_waitlist(email, plan)`.
- No almacenar el email en base de datos propia — Brevo es la fuente de verdad.
- Endpoint `AllowAny` — no requiere JWT.
- No enviar emails transaccionales desde este endpoint (Brevo maneja eso según configuración de la lista).
