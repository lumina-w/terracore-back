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

---

## core

### Tenant

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `name` | CharField(255) | Nombre de la finca/organización |
| `plan` | CharField(20) | `semilla` / `profesional` / `enterprise`; default `semilla` |
| `active` | BooleanField | default `True` |
| `trial_ends_at` | DateTimeField | null/blank; si presente, el tenant está en período de prueba |
| `created_at` | DateTimeField | auto_now_add |

`db_table = "tenants"`

---

## accounts

### User

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE; null/blank (superusuarios sin tenant) |
| `email` | EmailField | unique; USERNAME_FIELD |
| `full_name` | CharField(255) | default `""` |
| `role` | CharField(20) | `admin` / `operator` / `readonly`; default `readonly` |
| `is_active` | BooleanField | False hasta confirmar email; default `True` |
| `is_staff` | BooleanField | default `False` |
| `phone` | CharField(50) | blank; default `""` |
| `job_title` | CharField(255) | blank |
| `cargo` | CharField(100) | blank |
| `documento` | CharField(50) | blank |
| `direccion` | CharField(255) | blank |
| `avatar` | ImageField | upload_to `avatars/`; null/blank |
| `date_joined` | DateTimeField | default `timezone.now` |
| `code` | CharField(20) | blank; auto-generado `USR-NNN` en `save()` si tenant presente |
| `last_login` | DateTimeField | actualizado por `simplejwt` (`UPDATE_LAST_LOGIN=True`) |

`db_table = "users"`. Hereda de `AbstractBaseUser`, `PermissionsMixin`.

**`code` — auto-generación:** si `code` está vacío y `tenant_id` presente, `save()` genera `USR-{count:03d}` donde `count = User.objects.filter(tenant_id=tenant_id).count() + 1`.

### PasswordResetToken

| Campo | Tipo | Notas |
|---|---|---|
| `id` | AutoField PK | |
| `user` | FK → User | CASCADE |
| `token` | CharField(64) | unique, db_index; `secrets.token_urlsafe(48)[:64]` |
| `created_at` | DateTimeField | auto_now_add |
| `used_at` | DateTimeField | null/blank; si presente, token ya fue usado |

`is_valid()` → `used_at is None AND (now - created_at) ≤ 1 hora`.

### EmailConfirmationToken

| Campo | Tipo | Notas |
|---|---|---|
| `id` | AutoField PK | |
| `user` | OneToOneField → User | CASCADE |
| `code` | CharField(6) | unique; 6 dígitos aleatorios |
| `created_at` | DateTimeField | auto_now_add |
| `expires_at` | DateTimeField | `created_at + 15 min` |

`db_table = "email_confirmation_tokens"`. `is_valid()` → `expires_at > now`.

---

## animals

### Animal

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `code` | CharField(50) | unique_together con tenant |
| `name` | CharField(255) | |
| `type` | CharField(20) | `bovino` / `porcino` / `ovino` / `caprino` / `equino` / `avicola` / `otro` |
| `breed` | CharField(100) | blank |
| `birth_date` | DateField | null/blank |
| `weight_kg` | DecimalField(7,2) | null/blank |
| `health_status` | CharField(20) | `sano` / `enfermo` / `en_tratamiento` / `cuarentena` / `fallecido`; default `sano` |
| `location` | CharField(255) | blank |
| `purchase_price` | DecimalField(12,2) | null/blank; COP |
| `created_at` | DateTimeField | auto_now_add |

`db_table = "animals"`. `unique_together = [("tenant", "code")]`.

---

## inventory

### Supply

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `code` | CharField(50) | blank; default `""` |
| `name` | CharField(255) | |
| `category` | CharField(20) | `alimento` / `medicamento` / `vacuna` / `fertilizante` / `pesticida` / `combustible` / `forraje` / `semillas` / `limpieza` / `suplementos` / `otro` |
| `quantity` | DecimalField(10,2) | stock actual; default 0 |
| `min_quantity` | DecimalField(10,2) | umbral de alerta; default 0 |
| `unit` | CharField(50) | |
| `supplier` | CharField(255) | blank |
| `last_purchase` | DateField | null/blank |
| `unit_cost` | DecimalField(12,2) | null/blank; COP |

`db_table = "supplies"`. Propiedad: `is_low_stock` → `quantity < min_quantity`.

### Tool

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `code` | CharField(50) | blank; default `""` |
| `name` | CharField(255) | |
| `condition` | CharField(20) | `bueno` / `regular` / `en_mantenimiento` / `fuera_de_servicio`; default `bueno` |
| `last_maintenance` | DateField | null/blank |
| `notes` | TextField | blank |
| `purchase_cost` | DecimalField(12,2) | null/blank; COP |
| `maintenance_cost` | DecimalField(12,2) | null/blank; COP |

`db_table = "tools"`.

---

## health

### VaccineRecord

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `animal` | FK → Animal | CASCADE |
| `code` | CharField(20) | blank; default `""` |
| `vaccine_name` | CharField(255) | |
| `applied_at` | DateField | |
| `expires_at` | DateField | requerido |
| `responsible` | CharField(255) | blank |
| `dose` | DecimalField(7,2) | null/blank |
| `unit` | CharField(20) | blank |
| `result` | CharField(20) | `exitoso` / `reaccion` / `pendiente`; default `pendiente` |
| `treatment_cost` | DecimalField(12,2) | null/blank; COP |

`db_table = "vaccine_records"`. `ordering = ["-applied_at"]`.

**Propiedades:**
- `is_expired` → `expires_at < today`
- `is_due_soon` → `today ≤ expires_at ≤ today + 30 días`

**Nota:** no existe descuento automático de insumo ni creación de VaccineSchedule — esos efectos no están implementados.

---

## production

### ProductionBatch

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `batch_code` | CharField(30) | auto-generado; unique_together con tenant |
| `date` | DateField | |
| `product_type` | CharField(20) | `leche` / `huevo` / `cultivo` / `carne` / `queso` / `miel` / `lana` / `frutas` / `hortalizas` / `cafe` / `otro` |
| `quantity` | DecimalField(10,2) | |
| `unit` | CharField(50) | |
| `supplies_used` | JSONField | lista libre; default `[]` |
| `responsible` | CharField(255) | blank |
| `hours_worked` | DecimalField(5,2) | null/blank |
| `cost` | DecimalField(12,2) | null/blank |
| `sale_price` | DecimalField(12,2) | null/blank; COP, precio por unidad |
| `notes` | TextField | blank |

`db_table = "production_batches"`. `UniqueConstraint(fields=["tenant","batch_code"], condition=Q(deleted_at__isnull=True))` — partial index para soft-delete (ver sección final).

**`batch_code` — formato:** `{PREFIX}-{YYYY-MM-DD}-{NNN}`. Prefijos: `LCH` leche, `HVO` huevo, `CTL` cultivo, `CRN` carne, `QSO` queso, `MIL` miel, `LNA` lana, `FRU` frutas, `HRT` hortalizas, `CFE` café, `OTR` otro. Generado en `save()` con `select_for_update`.

---

## notifications

### Notification

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `tenant` | FK → Tenant | CASCADE |
| `recipient` | FK → User | CASCADE |
| `actor` | FK → User | null/blank; SET_NULL |
| `type` | CharField(50) | ver tipos abajo |
| `message` | TextField | |
| `read` | BooleanField | default `False` |
| `created_at` | DateTimeField | auto_now_add |
| `metadata` | JSONField | default `{}` |

`db_table = "notifications"`. `ordering = ["-created_at"]`.

**Tipos** (`type` choices):
`animal_created`, `animal_updated`, `animal_deleted`, `supply_created`, `supply_updated`, `supply_deleted`, `tool_created`, `tool_updated`, `tool_deleted`, `batch_created`, `batch_updated`, `batch_deleted`, `vaccine_created`, `vaccine_updated`, `vaccine_deleted`, `stock_low`, `csv_import_request`, `csv_import_approved`, `csv_import_rejected`

Generadas automáticamente vía señales Django (`post_save`/`post_delete`) en todos los modelos operativos. Se notifica a todos los usuarios `admin` del tenant, excluyendo al actor. `stock_low` se dispara cuando `supply.quantity <= supply.min_quantity`.

---

## billing

### LicenseCode

| Campo | Tipo | Notas |
|---|---|---|
| `id` | UUID PK | |
| `code` | CharField(32) | unique; generado con `secrets.token_urlsafe(18).upper()[:24]` |
| `plan` | CharField(20) | `semilla` / `profesional` / `enterprise` |
| `is_used` | BooleanField | default `False` |
| `used_by` | FK → Tenant | null/blank; SET_NULL |
| `created_at` | DateTimeField | auto_now_add |
| `used_at` | DateTimeField | null/blank |

`db_table = "license_codes"`. `LicenseCode.generate(plan)` crea un código nuevo.

---

## Relaciones clave

```
Tenant ──< User
Tenant ──< Animal
Tenant ──< Supply
Tenant ──< Tool
Tenant ──< VaccineRecord
Tenant ──< ProductionBatch
Tenant ──< LicenseCode      (used_by, nullable)
Tenant ──< Notification

Animal ──< VaccineRecord

User ──< PasswordResetToken
User ── EmailConfirmationToken  (OneToOne)
User ──< Notification           (recipient)
User ──< Notification           (actor, nullable)
```

### Nota — campos financieros

Los campos `purchase_price` (Animal), `unit_cost` (Supply), `purchase_cost`/`maintenance_cost` (Tool), `sale_price` (ProductionBatch) y `treatment_cost` (VaccineRecord) se almacenan en DB pero **no se exponen en sus serializers CRUD**. Son consumidos directamente por `finance/views.py` para el resumen financiero.

---

## Campos de sincronización (offline-first)

Los cinco modelos operativos (`Animal`, `Supply`, `Tool`, `ProductionBatch`, `VaccineRecord`) heredan `core.models.SyncFieldsMixin` y por ende ganan tres columnas comunes:

| Campo | Tipo | Notas |
|---|---|---|
| `updated_at` | DateTimeField | `auto_now=True`, indexado. Se refresca en cada `save()`. |
| `deleted_at` | DateTimeField | nullable + indexado. NULL = activo; valor = soft-deleted. Los endpoints CRUD filtran `deleted_at__isnull=True`. |
| `version` | PositiveIntegerField | default `1`. Incremento atómico vía `Model.objects.filter(pk=...).update(version=F('version')+1)` en cada UPDATE. INSERT mantiene `version=1`. |

Estos campos están expuestos como `read_only` en los serializers CRUD (`updated_at`, `version`) y son consumidos completos (incluyendo `deleted_at`) por el endpoint `/api/v1/sync/`.

### Unique constraint parcial

`Animal.unique_together = [("tenant","code")]` y `ProductionBatch.unique_together = [("tenant","batch_code")]` fueron reemplazados por `Meta.constraints` con `UniqueConstraint(condition=Q(deleted_at__isnull=True))`. Esto evita que un soft-delete bloquee la re-creación de un `code` / `batch_code` previamente usado.

```python
# Animal.Meta
constraints = [
    models.UniqueConstraint(
        fields=["tenant", "code"],
        condition=models.Q(deleted_at__isnull=True),
        name="uniq_animal_tenant_code_alive",
    ),
]
```

Soportado tanto en PostgreSQL (producción) como en SQLite (tests) vía partial index.

### Soft-delete

`perform_destroy()` en los cinco ViewSets ahora hace:

```python
instance.deleted_at = timezone.now()
instance.save()  # bump version automático
```

El borrado físico (`DELETE FROM`) ya no ocurre vía API. Los handlers `post_delete` de notificaciones siguen registrados como defensa, pero el camino oficial es el `pre_save` que detecta la transición `None → deleted_at` y emite la notificación `*_DELETED` desde `post_save`.
