# DATA_MODEL.md — Modelo de Datos

## Convenciones

- UUID como PK en todos los modelos (`uuid4`, `editable=False`).
- `tenant` FK en cada modelo operativo — filtra todos los querysets vía `TenantManager`.
- Migraciones siempre con nombre descriptivo; generadas con `makemigrations`.
- No eliminar campos existentes sin instrucción explícita.

---

## Reglas de Multitenancy

**Regla 1 — Filtro de tenant obligatorio:** todo queryset base filtra por `tenant_id` antes de responder. Ningún endpoint devuelve datos sin validar `tenant_id`.

**Regla 2 — tenant_id desde JWT:** el `tenant_id` se extrae del token JWT en cada request — nunca del body ni de la URL.

**Regla 3 — Aislamiento total:** un tenant nunca puede leer ni escribir datos de otro tenant, independientemente de los parámetros recibidos.

**Regla 4 — branch hereda tenant:** un `Branch` siempre pertenece al tenant del usuario autenticado. No es posible asignar un branch de otro tenant.

**Regla 5 — Validación de branch ownership:** cuando un endpoint recibe `?branch=<uuid>`, el backend debe verificar que `Branch.tenant_id` coincide con el `tenant_id` del JWT antes de filtrar. Si no coincide, retornar `403 Forbidden`. El `branch_id` nunca se acepta como confiable por sí solo — siempre se valida contra el tenant del usuario autenticado.

---

## core

### Tenant

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `name` | CharField(255) | Nombre de la finca/organización |
| `created_at` | DateTimeField | auto_now_add |

### Branch *(nuevo)*

Representa una sede o finca individual dentro de un tenant. Permite multitenancy con múltiples ubicaciones bajo el mismo tenant.

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `name` | CharField(255) | Nombre de la sede |
| `location` | CharField(255) | blank; descripción de ubicación geográfica |
| `active` | BooleanField | default `True`; sedes inactivas no aparecen en listados |
| `created_at` | DateTimeField | auto_now_add |

**Reglas:**
- Un tenant puede tener una o más sedes.
- Tenants en plan no-Enterprise operan con una sola sede (o sin sede explícita — `branch` null).
- Tenants en plan Enterprise pueden tener múltiples sedes y acceder al dashboard multifinca.
- El queryset de Branch filtra por `tenant_id` vía `TenantManager`.

---

## accounts

### User

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `email` | EmailField | unique, usado como username |
| `full_name` | CharField(255) | |
| `role` | CharField | `admin` / `operator` / `viewer` |
| `is_active` | BooleanField | False hasta confirmar email |
| `date_joined` | DateTimeField | auto_now_add |

### EmailConfirmationToken

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `user` | FK → User | CASCADE, OneToOne efectivo |
| `code` | CharField(6) | dígitos aleatorios |
| `created_at` | DateTimeField | auto_now_add |
| `expires_at` | DateTimeField | `created_at + 15 min` |

---

## animals

### Animal

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `branch` | FK → Branch | null/blank; sede a la que pertenece el animal *(nuevo)* |
| `code` | CharField(50) | unique_together con tenant |
| `name` | CharField(255) | |
| `type` | CharField | `bovino` / `porcino` / `ovino` / `caprino` / `equino` / `avicola` / `otro` |
| `breed` | CharField(100) | blank |
| `birth_date` | DateField | null/blank |
| `weight_kg` | DecimalField(7,2) | null/blank |
| `health_status` | CharField | `sano` / `enfermo` / `en_tratamiento` / `cuarentena` / `fallecido`; default `sano` |
| `location` | CharField(255) | blank |
| `created_at` | DateTimeField | auto_now_add |

**`health_status` — transición automática:** cuando se registra `VaccineRecord` con `result=exitoso` y el animal está en `en_tratamiento`, el sistema lo actualiza a `sano`. Ver lógica en `health/services.py`.

---

## inventory

### Supply

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `branch` | FK → Branch | null/blank; sede a la que pertenece el insumo *(nuevo)* |
| `name` | CharField(255) | |
| `category` | CharField | `alimento` / `medicamento` / `vacuna` / `fertilizante` / `pesticida` / `combustible` / `otro` |
| `quantity` | DecimalField(10,2) | stock actual; default 0 |
| `min_quantity` | DecimalField(10,2) | umbral de alerta; default 0 |
| `unit` | CharField(50) | ej. `ml`, `dosis`, `kg` |
| `supplier` | CharField(255) | blank |
| `last_purchase` | DateField | null/blank |

**Propiedad:** `is_low_stock` → `quantity < min_quantity`.

El stock se descuenta automáticamente cuando se registra un `VaccineRecord` que referencia este insumo. Si el resultado del descuento deja `quantity < min_quantity`, el dashboard expone la alerta.

### Tool

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `branch` | FK → Branch | null/blank; sede a la que pertenece la herramienta *(nuevo)* |
| `name` | CharField(255) | |
| `condition` | CharField | `bueno` / `regular` / `malo` / `fuera_de_servicio`; default `bueno` |
| `last_maintenance` | DateField | null/blank |
| `notes` | TextField | blank |

---

## health

### VaccineRecord

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `branch` | FK → Branch | null/blank; heredado de Animal al crear *(nuevo)* |
| `animal` | FK → Animal | CASCADE |
| `supply_used` | FK → Supply | null/blank; insumo (frasco/dosis) utilizado *(nuevo)* |
| `dose_quantity` | DecimalField(10,2) | null/blank; cantidad descontada del insumo *(nuevo)* |
| `vaccine_name` | CharField(255) | |
| `applied_at` | DateField | |
| `expires_at` | DateField | si presente, genera VaccineSchedule automático |
| `responsible` | CharField(255) | blank |
| `result` | CharField | `exitoso` / `reaccion` / `pendiente`; default `pendiente` |

**Propiedades:** `is_expired` → `expires_at < hoy`; `is_due_soon` → vence en ≤ 30 días.

**Efectos al crear (transacción atómica en `health/services.py`):**
1. Si `supply_used` presente: descuenta `dose_quantity` de `Supply.quantity`.
2. Si `expires_at` presente: crea `VaccineSchedule` con `scheduled_date = expires_at`.
3. Si `result=exitoso` y `animal.health_status=en_tratamiento`: actualiza animal a `sano`.

### VaccineSchedule *(nuevo)*

Representa un próximo refuerzo de vacuna programado automáticamente.

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `branch` | FK → Branch | null/blank; heredado de Animal al crear *(nuevo)* |
| `vaccine_record` | FK → VaccineRecord | CASCADE; registro que originó este schedule |
| `animal` | FK → Animal | CASCADE; desnormalizado para consultas eficientes |
| `vaccine_name` | CharField(255) | copiado de VaccineRecord al crear |
| `scheduled_date` | DateField | = `VaccineRecord.expires_at` del registro origen |
| `status` | CharField | `pendiente` / `completado` / `cancelado`; default `pendiente` |
| `created_at` | DateTimeField | auto_now_add |

**Reglas:**
- Se crea automáticamente en `health/services.py` al guardar un `VaccineRecord` con `expires_at`.
- Al registrar el refuerzo (nuevo `VaccineRecord` para el mismo animal y vacuna), el servicio debe marcar el schedule como `completado`.
- El dashboard expone el count de schedules con `status=pendiente` y `scheduled_date` en los próximos 30 días.

---

## production

### ProductionBatch

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `branch` | FK → Branch | null/blank; sede donde se generó el lote *(nuevo)* |
| `batch_code` | CharField(30) | auto-generado; unique_together con tenant |
| `date` | DateField | |
| `product_type` | CharField | `leche` / `carne` / `huevo` / `miel` / `lana` / `otro` |
| `quantity` | DecimalField(10,2) | |
| `unit` | CharField(50) | |
| `supplies_used` | JSONField | lista de insumos usados (referencia libre, no FK) |
| `responsible` | CharField(255) | blank |
| `hours_worked` | DecimalField(5,2) | null/blank |

**`batch_code` — formato:** `{PREFIX}-{YYYY-MM-DD}-{NNN}`. Prefijos: `LCH` leche, `CRN` carne, `HVO` huevo, `MIL` miel, `LNA` lana, `OTR` otro.

---

## imports

### ImportLog

Registro de cada importación masiva ejecutada por el tenant.

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `branch` | FK → Branch | null/blank; sede destino de la importación si aplica |
| `module` | CharField | `animals` / `supplies` / `tools` |
| `filename` | CharField(255) | nombre del archivo subido |
| `total_rows` | PositiveIntegerField | filas procesadas (excluye encabezado) |
| `created_count` | PositiveIntegerField | registros creados exitosamente |
| `error_count` | PositiveIntegerField | filas con error |
| `errors` | JSONField | array de `{ "row": int, "field": str, "message": str }` |
| `created_at` | DateTimeField | auto_now_add |
| `created_by` | FK → User | SET_NULL null/blank; usuario que ejecutó la importación |

**Reglas:**
- Se crea un `ImportLog` por cada `POST /api/v1/import/{module}/` ejecutado.
- `errors` almacena detalle de filas inválidas — puede ser array vacío si no hubo errores.
- `total_rows = created_count + error_count`.

---

## Relaciones clave

```
Tenant ──< User
Tenant ──< Branch
Tenant ──< Animal
Tenant ──< Supply
Tenant ──< Tool
Tenant ──< VaccineRecord
Tenant ──< VaccineSchedule
Tenant ──< ProductionBatch
Tenant ──< ImportLog

Branch ──< Animal           (nullable)
Branch ──< Supply           (nullable)
Branch ──< Tool             (nullable)
Branch ──< VaccineRecord    (nullable, heredado de Animal)
Branch ──< VaccineSchedule  (nullable, heredado de Animal)
Branch ──< ProductionBatch  (nullable)
Branch ──< ImportLog        (nullable)

Animal ──< VaccineRecord
Animal ──< VaccineSchedule

Supply ──< VaccineRecord    (supply_used, nullable)
VaccineRecord ──< VaccineSchedule

User ──< ImportLog          (created_by, nullable)
```

---

---

## Migraciones pendientes

Las siguientes migraciones deben crearse para implementar las nuevas funcionalidades:

| App | Cambio | Nombre sugerido |
|---|---|---|
| `core` | Crear modelo `Branch` | `0002_branch` |
| `animals` | Agregar `branch` FK nullable a `Animal` | `0002_animal_branch` |
| `inventory` | Agregar `branch` FK nullable a `Supply` y `Tool` | `0002_supply_tool_branch` |
| `production` | Agregar `branch` FK nullable a `ProductionBatch` | `0002_productionbatch_branch` |
| `health` | Agregar `supply_used` FK + `dose_quantity` a `VaccineRecord` | `0002_vaccinerecord_supply_integration` |
| `health` | Crear modelo `VaccineSchedule` + agregar `branch` FK a `VaccineRecord` y `VaccineSchedule` | `0003_vaccineschedule_branch` |
| `imports` | Crear app + modelo `ImportLog` | `0001_initial` |
