# TerraCore API Reference

## Base URL

```
https://terracoreapp.co/api/v1
```

Local: `http://localhost:8000/api/v1`

## Authentication

All endpoints except those marked **No** require:

```
Authorization: Bearer <access_token>
```

| Token | Lifetime | Notes |
|-------|----------|-------|
| Access | 15 minutes | Include in every request |
| Refresh | 7 days | Rotate on use — old token invalidated |

## Response Format

### Success (2xx)

Each endpoint returns its own shape. Consult the Swagger docs or the specific endpoint section below for the exact fields.

### Error (4xx / 5xx) — Contrato estándar

**Todos** los errores devuelven un objeto con `detail` como clave principal. Nunca hay una clave `error` o `errors` a nivel raíz salvo los casos documentados abajo.

#### Caso 1 — Mensaje simple

```json
{
  "detail": "Mensaje en español claro para el usuario."
}
```

Aplica a: auth, permisos, recursos no encontrados, errores de negocio sin contexto adicional.

#### Caso 2 — Errores de campo (validación de formulario)

```json
{
  "detail": "Hay errores en los campos enviados. Revisa la información e intenta de nuevo.",
  "errors": {
    "email": ["El email ya está registrado."],
    "password": ["Debe tener al menos 10 caracteres.", "Debe contener al menos una mayúscula."]
  }
}
```

`errors` solo aparece cuando hay errores a nivel de campo. Cada campo mapea a un array de strings,
salvo los campos de lista anidada descritos en el Caso 2b.
El frontend puede mostrar `detail` como mensaje global y usar `errors[campo]` para destacar campos individuales.

#### Caso 2b — Errores dentro de una lista anidada

Cuando el campo inválido es una colección de objetos anidados (hoy solo `items` en
`POST`/`PUT /api/v1/finance/purchases/`), `errors[campo]` **no** es un array de strings: es un
objeto indexado por la posición del elemento que falló. Los elementos válidos no aparecen.

```json
{
  "detail": "Hay errores en los campos enviados. Revisa la información e intenta de nuevo.",
  "errors": {
    "items": {
      "1": {
        "unit_cost": ["Se requiere un número válido."]
      }
    }
  }
}
```

El índice es la posición en el array que envió el cliente, empezando en `0`. En el ejemplo falló
el segundo ítem; el primero y el tercero eran válidos y por eso se omiten.

Esta forma la impone Django REST Framework 3.18 en adelante. Hasta 3.17 el mismo error salía como
un array con una entrada por ítem enviado y objetos vacíos en los válidos, que este backend
terminaba serializando como reprs de Python inservibles para el frontend.

Un error que valide la lista **completa** (por ejemplo, una compra sin ningún ítem) no pasa por
esta forma indexada y conserva el array plano del Caso 2:

```json
{
  "detail": "Hay errores en los campos enviados. Revisa la información e intenta de nuevo.",
  "errors": {
    "items": ["La compra debe tener al menos un ítem."]
  }
}
```

#### Caso 3 — Error de negocio con contexto

Algunos errores incluyen datos adicionales junto con `detail` para que el frontend pueda mostrar información precisa sin parsear el string.

**Stock insuficiente:**
```json
{
  "detail": "Stock insuficiente para descontar 10 L de 'Vacuna A'. Disponible: 5 L.",
  "available": 5.0,
  "requested": 10.0,
  "unit": "L"
}
```

**Insumos insuficientes en lote de producción:**
```json
{
  "detail": "Stock insuficiente para uno o más insumos requeridos en el lote. Revisa las cantidades disponibles antes de registrar la producción.",
  "insumos_insuficientes": [
    {
      "supply_id": "uuid",
      "supply_name": "Vacuna A",
      "available": 5.0,
      "requested": 10.0
    }
  ]
}
```

**Límite de usuarios del plan:**
```json
{
  "detail": "Alcanzaste el límite de 5 usuarios en tu plan SEMILLA. Mejora a Profesional para agregar más miembros a tu equipo.",
  "current_count": 5,
  "limit": 5,
  "plan": "SEMILLA",
  "upgrade_url": "https://terracoreapp.co/#precios"
}
```

#### Caso 4 — Restricción de plan (módulo no disponible)

```json
{
  "detail": {
    "message": "Este módulo no está disponible en tu plan actual.",
    "current_plan": "semilla",
    "required_plan": "profesional",
    "upgrade_url": "https://terracoreapp.co/#precios"
  }
}
```

En este caso `detail` es un objeto (no un string). Aplica exclusivamente a endpoints bloqueados por plan.
`current_plan` es `Tenant.plan`, la única fuente del plan: no existe un plan `trial`, un tenant en
prueba se gatea por el plan que está probando.

#### Caso 5 — Trial expirado (middleware)

```json
{
  "detail": "Tu trial ha expirado. Adquiere un plan para continuar.",
  "recommend_plan": "SEMILLA",
  "redirect": "https://terracoreapp.co/#precios"
}
```

#### Resumen para el frontend

```js
// Cómo consumir cualquier error de la API:
const err = await res.json();

// Siempre hay un mensaje legible:
showToast(typeof err.detail === 'string' ? err.detail : err.detail.message);

// Si hay errores de campo:
if (err.errors) {
  Object.entries(err.errors).forEach(([field, value]) => {
    if (Array.isArray(value)) {
      highlightField(field, value[0]);
    } else {
      // Caso 2b: lista anidada. `value` es { indice: { subcampo: [mensajes] } }.
      Object.entries(value).forEach(([index, itemErrors]) => {
        Object.entries(itemErrors).forEach(([subfield, msgs]) => {
          highlightField(`${field}[${index}].${subfield}`, msgs[0]);
        });
      });
    }
  });
}

// Si hay contexto de stock:
if (err.available !== undefined) {
  showStockInfo(err.available, err.requested, err.unit);
}
```

## OpenAPI / Swagger

Full interactive documentation available at:

| URL | Description |
|-----|-------------|
| `/api/v1/schema/` | OpenAPI 3 schema (JSON/YAML) |
| `/api/v1/docs/` | Swagger UI |
| `/api/v1/redoc/` | ReDoc |

Access is restricted to internal staff (`is_staff`, DRF `IsAdminUser`), set by
`SERVE_PERMISSIONS` in `SPECTACULAR_SETTINGS`. Without credentials the three URLs answer
`401`; an authenticated non-staff user, tenant admins included, gets `403`. They accept a
staff JWT (`Authorization: Bearer ...`) or the Django admin session: log in at
`/lw-console/` (through the SSH tunnel in production) and open the docs on the same host.

---

## Endpoints

### Auth — `/api/v1/auth/`

#### POST `/register/`
Register a new account. Sends confirmation email.

**Body:**
```json
{
  "email": "user@example.com",
  "password": "StrongPass123!",
  "first_name": "Juan",
  "last_name": "García"
}
```

#### POST `/login/`
Authenticate and receive tokens.

**Body:**
```json
{ "email": "user@example.com", "password": "StrongPass123!" }
```

**Response:**
```json
{
  "data": {
    "access": "<jwt>",
    "refresh": "<jwt>",
    "user": { "id": "...", "email": "...", "role": "admin" }
  }
}
```

#### POST `/refresh/`
Rotate the refresh token.

**Body:** `{ "refresh": "<refresh_token>" }`

#### POST `/logout/`
Blacklist the refresh token. **Requires auth.**

**Body:** `{ "refresh": "<refresh_token>" }`

#### POST `/forgot-password/`
Send password reset email.

**Body:** `{ "email": "user@example.com" }`

#### POST `/reset-password/`
Confirm password reset using token from email.

**Body:** `{ "token": "<reset_token>", "password": "NewPass123!" }`

#### POST `/confirm-email/`
Verify email address using the 6-digit code from the confirmation email.

**Body:** `{ "email": "user@example.com", "code": "123456" }`

El `email` es obligatorio: el código por sí solo no identifica una cuenta.
Sin él, acertar cualquier código de los 10^6 posibles activaba una cuenta
ajena y devolvía sus JWT. El token se invalida tras 5 intentos fallidos, y
todos los fallos (email desconocido, código incorrecto, código expirado,
token quemado) responden `400` con el mismo mensaje.

#### GET `/me/`
Return authenticated user profile. **Requires auth.**

No incluye el plan: vive solo en `Tenant.plan` y se lee en `GET /billing/status/`.

#### PATCH `/me/`
Update profile fields. **Requires auth.**

#### POST `/google/`
Authenticate with Google access token.

**Body:** `{ "access_token": "<google_access_token>" }`

El token se valida contra `oauth2.googleapis.com/tokeninfo`: su `aud` debe
estar en `GOOGLE_OAUTH_ALLOWED_CLIENT_IDS` (un token emitido para otra app
no sirve) y `email_verified` debe ser verdadero. Si esa variable está vacía
el endpoint rechaza todo, no pasa de largo.

#### POST `/resend-confirmation/`
Re-send email confirmation.

**Body:** `{ "email": "user@example.com" }`

Responde siempre `200` con el mismo mensaje, exista o no la cuenta y esté o
no confirmada, para no revelar qué correos están registrados.

---

### Animals — `/api/v1/animals/`

All endpoints require auth. All results scoped to tenant. El listado acepta
`?facility=<uuid>` (ver [Filtro `?facility=`](#filtro-facilityuuid)).

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/animals/` | List all animals (supports filtering) |
| `POST` | `/animals/` | Create animal |
| `GET` | `/animals/{id}/` | Animal detail |
| `PATCH` | `/animals/{id}/` | Update animal |
| `DELETE` | `/animals/{id}/` | Delete animal |

**Animal fields:**
```json
{
  "id": "uuid",
  "name": "string",
  "code": "string",
  "type": "string",
  "health_status": "healthy|sick|recovering",
  "birth_date": "YYYY-MM-DD",
  "facility": "uuid|null",
  "tenant": "uuid"
}
```

---

### Crops — `/api/v1/crops/`

Registro de cultivos, con la misma forma que Animals: alcance por tenant, código
único por tenant, borrado suave y `?facility=<uuid>` en el listado (ver
[Filtro `?facility=`](#filtro-facilityuuid)). Disponible desde el plan Semilla.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/crops/` | List crops (supports filtering) |
| `POST` | `/crops/` | Create crop |
| `GET` | `/crops/{id}/` | Crop detail |
| `PATCH` | `/crops/{id}/` | Update crop |
| `DELETE` | `/crops/{id}/` | Soft-delete crop |
| `POST` | `/crops/import/` | Bulk CSV import (admin only) |

**Crop fields:**
```json
{
  "id": "uuid",
  "code": "string",
  "type": "platano|cacao|maiz|cafe|otro",
  "variety": "string",
  "area_hectares": "decimal",
  "planting_date": "YYYY-MM-DD",
  "status": "activo|cosechado|perdido|otro",
  "facility": "uuid|null",
  "note": "string"
}
```

**Filtros del listado:** `search`, `type` (multivalor), `status` (multivalor),
`facility`, `planting_date_min`, `planting_date_max`, `area_min`, `area_max`,
`ordering`.

**Import.** `POST /crops/import/` con `{"records": [...]}`, cada registro con la
forma de arriba. Valida el archivo entero antes de escribir nada: si una fila
falla, no se crea ninguna y la respuesta es `400` con `error_rows` y el detalle
por campo. Mismo contrato que `POST /animals/import/`.

**Export.** La exportación pasa por el flujo de `/api/v1/exports/`, con
`module: "cultivos"`.

---

### Inventory — `/api/v1/inventory/`

Insumos y herramientas tienen un campo `facility` opcional y sus listados aceptan
`?facility=<uuid>` (ver [Filtro `?facility=`](#filtro-facilityuuid)).

#### Supplies

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/supplies/` | List supplies |
| `POST` | `/inventory/supplies/` | Create supply |
| `GET` | `/inventory/supplies/{id}/` | Supply detail |
| `PATCH` | `/inventory/supplies/{id}/` | Update supply |
| `DELETE` | `/inventory/supplies/{id}/` | Soft delete supply |
| `GET` | `/inventory/supplies/stats/` | Quantities grouped by category |
| `POST` | `/inventory/supplies/import/` | Bulk import from a `records` list (Admin) |
| `POST` | `/inventory/supplies/bulk-delete/` | Soft delete an `ids` list |
| `POST` | `/inventory/supplies/{id}/adjust-stock/` | Adjust stock: `tipo` = `entrada` or `salida` |
| `POST` | `/inventory/supplies/{id}/decrease-stock/` | Consume stock by `quantity` with a `reason` |
| `GET` | `/inventory/supplies/{id}/movements/` | Paginated movement history for that supply |

#### Tools

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/tools/` | List tools |
| `POST` | `/inventory/tools/` | Create tool |
| `GET` | `/inventory/tools/{id}/` | Tool detail |
| `PATCH` | `/inventory/tools/{id}/` | Update tool |
| `DELETE` | `/inventory/tools/{id}/` | Soft delete tool |
| `POST` | `/inventory/tools/import/` | Bulk import from a `records` list (Admin, Professional or Enterprise) |

#### Stock movements

Cada entrada o salida de un insumo queda registrada como `StockMovement`.
Escribir exige rol Operario o Admin; Readonly solo lee.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/movements/` | List movements |
| `POST` | `/inventory/movements/` | Create movement |
| `GET` | `/inventory/movements/{id}/` | Movement detail |
| `PATCH` | `/inventory/movements/{id}/` | Edit `nota` / `reason` only, never the amount |
| `DELETE` | `/inventory/movements/{id}/` | Undo the stock delta and drop the record |
| `POST` | `/inventory/movements/{id}/reverse/` | Create the opposite movement, keeping both |

`reverse` y `DELETE` no son lo mismo y no son intercambiables:

- `reverse` deja rastro. Crea un movimiento inverso (entrada → salida,
  salida → entrada) por la misma cantidad; el original sigue en el historial.
  Es lo correcto para corregir un movimiento ya contabilizado.
- `DELETE` borra el rastro. Revierte el delta sobre el stock y elimina el
  registro, como si el movimiento nunca hubiera existido. Es para el error de
  captura recién cometido.

Un Operario solo puede editar o eliminar dentro de los 10 minutos siguientes al
movimiento; un Admin no tiene esa ventana.

Ambos rechazan la operación si el stock resultante quedaría negativo, con
`400` y el detalle de lo disponible frente a lo requerido:

```json
{
  "detail": "Stock insuficiente para invertir: disponible 5.0 kg, se requieren 10.0 kg.",
  "available": 5.0,
  "requested": 10.0
}
```

---

### Production — `/api/v1/production/`

Standard CRUD on production batches. El listado acepta `?facility=<uuid>` y el lote
tiene un campo `facility` opcional (ver [Filtro `?facility=`](#filtro-facilityuuid)).

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/production/` | List batches |
| `POST` | `/production/` | Create batch |
| `GET` | `/production/{id}/` | Batch detail |
| `PATCH` | `/production/{id}/` | Update batch |
| `DELETE` | `/production/{id}/` | Delete batch |

#### Filtro `?category_group=ganaderia|cultivos`

Corta el listado por la mitad del negocio a la que pertenece el tipo de producto:

| Grupo | `product_type` |
|---|---|
| `ganaderia` | `leche`, `huevo`, `carne`, `queso`, `miel`, `lana`, `otro` |
| `cultivos` | `cultivo`, `frutas`, `hortalizas`, `cafe`, `otro` |

`otro` aparece en los dos a propósito: es el cajón de sastre, y dejarlo fuera de
un grupo escondería lotes de todo listado filtrado. Sin el parámetro se devuelve
el consolidado de ambos grupos, que es el comportamiento de siempre. Se combina
con `product_type`: el filtro más estrecho manda.

#### Campo `crop`

El lote acepta un `crop` opcional (uuid de `/crops/`) para trazar de qué cultivo
salió. Solo lo admiten los `product_type` del grupo `cultivos`; en un lote
ganadero la API responde `400`. Los lotes existentes lo tienen en `null`.

---

### Health — `/api/v1/health/`

**Note:** `/api/v1/health/` (no trailing resource) is a liveness probe that runs a
real `SELECT 1` against the database: returns `200 {"status": "ok"}` when the query
succeeds and `503 {"status": "db_error"}` when it fails.
Vaccine endpoints are under `/api/v1/vaccines/` or similar — check Swagger for exact paths.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/vaccines/` | List vaccine records |
| `POST` | `/vaccines/` | Create vaccine record |
| `GET` | `/vaccines/{id}/` | Vaccine detail |
| `PATCH` | `/vaccines/{id}/` | Update vaccine record |
| `DELETE` | `/vaccines/{id}/` | Delete vaccine record |
| `GET` | `/health/vaccines/import-template/` | Plantilla CSV del import (admin) |
| `POST` | `/health/vaccines/import/` | Import de historiales sanitarios (admin) |

#### Import de historiales sanitarios

`GET /health/vaccines/import-template/` devuelve un `text/csv` con la cabecera
esperada y una fila de ejemplo:

```
animal_code,vaccine_name,applied_at,expires_at,dose,unit,result,treatment_cost
ANI-001,Aftosa,2025-03-14,2026-03-14,2,ml,exitoso,25000
```

`POST /health/vaccines/import/` recibe `{"records": [...]}` con esas columnas. El
animal viaja por `animal_code`, no por uuid, porque es el identificador que ve
quien llena la plantilla; se resuelve contra los animales del tenant y un código
inexistente es un error de fila. Se acepta `animal` (uuid) para quien reimporte
un archivo exportado sin editar.

Validación en dos fases, igual que Animals: si una fila falla no se crea ninguna,
y la respuesta es `400` con `error_rows` y el detalle por campo.

El import **no descuenta insumos**: ese consumo ya ocurrió cuando se aplicó la
vacuna y moverlo hoy falsearía el inventario actual. Un registro con
`supply_used` o `quantity_used` se rechaza con un mensaje que lo dice.

---

### Notifications — `/api/v1/notifications/`

Las notificaciones las generan señales `post_save` / `post_delete` sobre los
modelos operativos. Cada una pertenece a un destinatario (`recipient`) dentro
del tenant: un usuario solo ve las suyas, salvo en el listado global.

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/notifications/` | Yes | Tus notificaciones, no leídas primero. `count` es el número de no leídas |
| `GET` | `/notifications/?global=true` | Yes | Todas las del tenant, no solo las tuyas. `count` es el total |
| `GET` | `/notifications/recent/` | Yes | Last 10 activity events |
| `POST` | `/notifications/read/` | Yes | Marca varias como leídas |
| `POST` | `/notifications/log-csv/` | Yes | Registra una exportación o importación CSV como actividad |
| `GET` | `/notifications/{id}/` | Yes | Detalle, con `metadata` enriquecida |
| `PATCH` | `/notifications/{id}/` | Yes | Marca esa notificación como leída |
| `DELETE` | `/notifications/{id}/` | Yes | Elimina esa notificación |
| `GET` `PATCH` `DELETE` | `/notifications/{id}/mark-read/` | Yes | Misma vista que `/notifications/{id}/`: la ruta es un alias, no un endpoint aparte |

`POST /notifications/read/` acepta una lista `ids` y marca solo esas. Si la
omites o va vacía, marca como leídas **todas** tus notificaciones pendientes:

```json
{ "ids": ["550e8400-e29b-41d4-a716-446655440000"] }
```

Responde `{"detail": "ok"}` en ambos casos. Es idempotente: las que ya estaban
leídas no se tocan ni cambian su `leida_at`.

Las rutas de detalle solo resuelven notificaciones cuyo `recipient` eres tú
dentro de tu tenant. Cualquier otro id responde `404`, no `403`: no se revela
si la notificación existe para otro usuario.

---

### Dashboard — `/api/v1/dashboard/`

Read-only aggregated metrics for the authenticated tenant. Acepta
`?facility=<uuid>` para acotar las métricas a una sede (ver
[Filtro `?facility=`](#filtro-facilityuuid)).

---

### Finance — `/api/v1/finance/`

Módulo de Finanzas, vendido en los 3 planes con profundidad creciente. El gating
depende del endpoint. La escritura (POST/PUT/PATCH) exige rol Operario o Admin
(`IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly`); Readonly solo lee.

`summary/`, `batch-costs/`, `purchases/` y `losses/` aceptan `?facility=<uuid>`.
`statements/` no, porque el histórico es consolidado, y `suppliers/` tampoco, porque un
proveedor es de la empresa y no de una sede (ver
[Filtro `?facility=`](#filtro-facilityuuid)).

Niveles de plan usados abajo:
- **Semilla+** = `IsSemillaOrAbove` (autoriza `semilla`, `profesional`, `enterprise`).
- **Profesional+** = `IsProfessionalOrEnterprise`.
- **Enterprise** = `IsEnterprise`.

| Method | Path | Auth | Plan | Description |
|--------|------|:----:|------|-------------|
| `GET` | `/finance/summary/` | Yes | Semilla+ | P&L del mes en curso, calculado on-demand (no persiste). El payload escala por plan (ver abajo) |
| `GET` | `/finance/statements/` | Yes | Semilla+ | Histórico de P&L (`FinancialStatement`). Al listar genera/actualiza el statement del mes en curso. Campos expuestos según plan |
| `GET` | `/finance/statements/{id}/` | Yes | Semilla+ | Detalle de un statement. `403` para un usuario acotado por sede, igual que el listado |
| `GET` | `/finance/batch-costs/` | Yes | Profesional+ | Ranking de rentabilidad por lote (ordenado por `margin_pct` desc). Backfill perezoso de lotes sin costo calculado |
| `GET` | `/finance/batch-costs/{id}/` | Yes | Profesional+ | Detalle de costo/margen de un lote |
| `GET/POST` | `/finance/suppliers/` | Yes | Profesional+ | CRUD de proveedores |
| `GET/PATCH/DELETE` | `/finance/suppliers/{id}/` | Yes | Profesional+ | Detalle/edición/soft-delete de proveedor |
| `GET/POST` | `/finance/purchases/` | Yes | Profesional+ | CRUD de compras (con ítems anidados; `total_amount` se calcula de los ítems) |
| `GET/PATCH/DELETE` | `/finance/purchases/{id}/` | Yes | Profesional+ | Detalle/edición/soft-delete de compra |
| `GET/POST` | `/finance/losses/` | Yes | Enterprise | CRUD de registro de pérdidas |
| `GET/PATCH/DELETE` | `/finance/losses/{id}/` | Yes | Enterprise | Detalle/edición/soft-delete de pérdida |

**Payload de `/finance/summary/` por plan:**
- **Trial / Semilla:** `ingresos_mes`, `ingresos_detalle` (por producto), `gastos_salud_mes`,
  `utilidad_estimada`, `valor_inventario`, `valor_herramientas`, `valor_hato`,
  `patrimonio_estimado`.
- **Profesional:** lo anterior + bloque `gastos` (`salud`, `insumos`, `produccion`,
  `herramientas`, `total`). `supply_expenses` (insumos) se agrega desde `Purchase` del período.
- **Enterprise:** lo anterior + `costos_fijos`, `costos_variables`, `perdidas` (suma de
  `LossRecord` del período). `costos_fijos`/`costos_variables` quedan en `0` (sin fuente de
  datos aún, editables a futuro).

**Alerta automática (Profesional+):** al guardar un lote de producción, si su costo
supera el ingreso proyectado (`total_cost > quantity × sale_price`), se genera una
notificación `lote_sobrecosto` para los admins. No se re-notifica mientras el lote siga
en rojo.

**Fuera de alcance (pendiente):** vista financiera por sede y consolidada (depende de la
entidad Facility), integración DIAN/NIIF, API de integraciones externas y forecasting.

---

### Sedes (`/api/v1/facilities/`)

Ubicaciones físicas de la operación (finca/sala/corral) y asignación de acceso de
usuarios a sedes. Disponible en todos los planes. La **lectura** es para cualquier
usuario autenticado del tenant; la **escritura de sedes** exige rol Admin
(`IsAdminRole | IsSafeMethodOnly`) y la **gestión de permisos** exige rol Admin en
todas las operaciones (`IsAdminRole`).

| Method | Path | Auth | Rol | Description |
|--------|------|:----:|-----|-------------|
| `GET` | `/facilities/` | Yes | Cualquiera | Lista las sedes del tenant (excluye soft-deleted) |
| `POST` | `/facilities/` | Yes | Admin | Crea una sede. Valida el tope por plan (ver abajo) |
| `GET` | `/facilities/{id}/` | Yes | Cualquiera | Detalle de una sede |
| `PUT/PATCH` | `/facilities/{id}/` | Yes | Admin | Edita una sede |
| `DELETE` | `/facilities/{id}/` | Yes | Admin | Soft-delete de la sede |
| `GET` | `/facilities/permissions/` | Yes | Admin | Lista las asignaciones usuario↔sede del tenant |
| `POST` | `/facilities/permissions/` | Yes | Admin | Asigna acceso de un usuario a una sede (`user`, `facility`, `role` opcional) |
| `GET` | `/facilities/permissions/{id}/` | Yes | Admin | Detalle de una asignación |
| `DELETE` | `/facilities/permissions/{id}/` | Yes | Admin | Revoca el acceso (hard-delete) |

**Tope de sedes por plan** (validado al crear, mismo formato de error que el límite de
usuarios): Trial `1`, Semilla `1`, Profesional `5`, Enterprise sin límite. Al superarlo,
`400` con `{"detail", "current_count", "limit", "plan", "upgrade_url"}`. Las sedes con
soft-delete no cuentan contra el tope.

**Campos de `Facility`:** `name` (único por tenant), `type` (`farm`/`room`/`pen`/`other`,
default `farm`), `address`, `is_active`. Un nombre duplicado devuelve `400`.

**`UserFacilityPermission` (híbrido):** hoy solo controla **a qué sedes** accede un
usuario, y lo hace en todos los listados y agregados con sede: un usuario con filas
asignadas ve únicamente esas sedes, y un usuario sin ninguna fila sigue viendo el
consolidado. El recorte se suma al de tenant, nunca lo sustituye. El campo `role`
existe en el schema pero **no se usa para autorización todavía**: el rol efectivo
sigue siendo `User.role` (global). No hay endpoint de update; para cambiar un acceso
se borra y se recrea. Asignar una sede de otro tenant o repetir una asignación
`(user, facility)` existente devuelve `400`.

Un usuario acotado que pide `?facility=` de una sede que no tiene asignada recibe una
lista vacía, no sus datos. `GET /finance/statements/` se le rechaza con `403`: el
histórico no tiene columna de sede, así que no se puede servir recortado. El detalle
`GET /finance/statements/{id}/` se le rechaza igual, con el mismo `403` y el mismo
`detail`: sirve la misma fila consolidada que el listado, así que negar solo el listado
dejaba la lectura abierta por id.

**Modelos con sede:** `Animal`, `Crop`, `ProductionBatch`, `Supply`, `Tool`, `Purchase` y
`LossRecord` tienen un FK opcional `facility` (`on_delete=PROTECT`), escribible desde
sus serializers. En `Animal` convive con el campo de texto `location` (aún no
reemplazado). `VaccineRecord` **no** tiene sede propia: hereda la de su animal, que es la
única fuente de verdad. No se puede borrar una sede con registros asociados.

#### Filtro `?facility=<uuid>`

Aceptado por los listados y los agregados que leen esos modelos:

| Endpoint | Efecto del filtro |
|---|---|
| `GET /animals/` | Animales de esa sede |
| `GET /crops/` | Cultivos de esa sede |
| `GET /production/` | Lotes de esa sede |
| `GET /inventory/supplies/`, `GET /inventory/tools/` | Stock y herramientas de esa sede |
| `GET /health/vaccines/` | Vacunas de los animales de esa sede (`animal__facility`) |
| `GET /dashboard/` | Las 7 métricas acotadas (las vacunas, vía `animal__facility`) |
| `GET /finance/summary/` | P&L del mes de esa sede; el payload incluye `facility` |
| `GET /finance/batch-costs/` | Ranking de márgenes de los lotes de esa sede |
| `GET /finance/purchases/` | Compras registradas contra esa sede |
| `GET /finance/losses/` | Pérdidas registradas contra esa sede |

Reglas:

- **Sin el parámetro la respuesta es consolidada** (todas las sedes), que es el
  comportamiento previo. Ningún cliente existente cambia de comportamiento.
- Una sede inexistente, con soft-delete, de otro tenant o un uuid mal formado devuelve
  `400 {"detail": "Sede no encontrada."}`, nunca una lista vacía que se leería como
  "esta sede no tiene datos".
- Los registros **sin sede asignada** solo aparecen en el consolidado. Mientras queden
  datos sin asignar, la suma de las sedes no da el consolidado.
- `GET /finance/statements/` **no** acepta el filtro y devuelve `400` si se le pasa: el
  histórico persistido tiene una fila por (tenant, período) sin columna de sede, así que
  guardarlo por sede pisaría el consolidado. Para el P&L de una sede está
  `/finance/summary/?facility=`.
- `GET /finance/suppliers/` es siempre consolidado: un proveedor se contrata a nivel de
  empresa y se le compra desde cualquier sede, así que `Supplier` no tiene columna de
  sede. El parámetro se ignora en vez de devolver `400`, para que un cliente con selector
  de sede global pueda seguir cargando el catálogo. La sede vive en la compra
  (`/finance/purchases/?facility=`), que es donde el dato existe.

---

### Exports (`/api/v1/exports/`)

Solicitud y aprobación de exportaciones CSV. **Requiere plan Profesional o Enterprise**
en todos los endpoints (`IsProfessionalOrEnterprise`); los planes Trial y Semilla reciben `403`.
Aprobar y rechazar además requieren rol Admin (`IsAdminRole`).

| Method | Path | Auth | Plan | Rol | Description |
|--------|------|:----:|------|-----|-------------|
| `POST` | `/exports/request/` | Yes | Profesional/Enterprise | Cualquiera | Crea una solicitud de exportación (`module`, `row_count`) en estado `pending` |
| `GET` | `/exports/check/?module=<módulo>` | Yes | Profesional/Enterprise | Cualquiera | Indica si hay una exportación aprobada pendiente de consumir para ese módulo |
| `POST` | `/exports/{id}/consume/` | Yes | Profesional/Enterprise | Cualquiera | Marca una exportación aprobada como `consumed` |
| `PATCH` | `/exports/{id}/approve/` | Yes | Profesional/Enterprise | Admin | Aprueba una solicitud `pending` |
| `PATCH` | `/exports/{id}/reject/` | Yes | Profesional/Enterprise | Admin | Rechaza una solicitud `pending` |

Módulos válidos: `animales`, `cultivos`, `insumos`, `herramientas`, `produccion`,
`salud`.

---

### Billing — `/api/v1/billing/`

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/billing/status/` | Yes | Plan, tipo de operación, trial, estado de facturación y cancelación programada |
| `PATCH` | `/billing/status/` | Admin | Cambiar el tipo de operación del tenant |
| `POST` | `/billing/activate/` | Yes | Activate a license code |
| `GET` | `/billing/payment-method/` | Yes | Tarjeta registrada |
| `POST` | `/billing/payment-method/` | Admin | Registrar o reemplazar tarjeta |
| `DELETE` | `/billing/payment-method/` | Admin | Quitar tarjeta. Deja al tenant en `past_due` |
| `GET` | `/billing/payments/` | Yes | Histórico de pagos (paginado) |
| `POST` | `/billing/cancel/` | Admin | Programar cancelación con 30 días de aviso |
| `DELETE` | `/billing/cancel/` | Admin | Revocar una cancelación aún no efectiva |
| `POST` | `/billing/webhook/` | No | Webhook de Wompi (firmado, no requiere JWT) |

#### Tipo de operación

`GET /billing/status/` incluye `operation_type`, que dice qué produce el cliente
y por tanto qué módulos le corresponden: `ganadera` esconde Cultivos, `agricola`
esconde Animales y `mixta` muestra ambos. El default es `mixta`, así que ningún
tenant existente pierde de vista un módulo que ya usaba.

```json
{ "operation_type": "mixta" }
```

`PATCH /billing/status/` lo cambia y solo lo puede llamar un admin. Acepta un
único campo y devuelve el valor guardado:

```json
{ "operation_type": "agricola" }
```

Un valor fuera de `ganadera|agricola|mixta` es `400`. Vive en `/billing/status/`
y no en una ruta propia porque es el endpoint que el cliente ya consulta antes de
pintar el menú: separarlo obligaría a dos llamadas para la misma decisión.

El backend no bloquea los módulos por tipo de operación: `operation_type` decide
qué se muestra, y el gate de acceso sigue siendo el plan y el rol.

#### Cancelación de suscripción

`POST /billing/cancel/` no corta el servicio en el momento. Fija
`cancellation_effective_at` a 30 días vista, que es el aviso que prometen los
Términos, y hasta esa fecha:

- el servicio sigue **activo y con escritura**,
- **no se cobra** ninguna renovación (el dispatcher mensual salta a los tenants
  con cancelación programada),
- se puede revocar con `DELETE /billing/cancel/`.

Es idempotente: repetir el `POST` devuelve la misma fecha, no la desplaza.

```json
{
  "detail": "Cancelación programada. Conservas el servicio hasta la fecha indicada.",
  "cancellation_requested_at": "2026-07-24T19:40:00Z",
  "cancellation_effective_at": "2026-08-23",
  "notice_days": 30
}
```

Llegada la fecha, la tarea diaria `billing.tasks.apply_scheduled_cancellations`
pone `billing_status = "cancelled"`. **No se borra ningún dato**: el tenant queda
en solo lectura (`active` sigue en `True`), de modo que el cliente puede seguir
consultando y exportando su información.

---

### Utility

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/health/` | No | Liveness probe con `SELECT 1`: `200 {"status": "ok"}` o `503 {"status": "db_error"}` |
| `POST` | `/waitlist/` | No | Add email to waitlist (Brevo) |

---

## Códigos HTTP

| Código | Cuándo ocurre | `detail` típico |
|--------|--------------|-----------------|
| `400` | Validación de campo, regla de negocio inválida, dato faltante | String en español con descripción del error |
| `401` | Sin token o token expirado | `"Tu sesión expiró. Inicia sesión de nuevo."` |
| `403` | Sin permiso por rol o plan | `"No tienes permiso para realizar esta acción."` |
| `404` | Recurso no existe o no pertenece al tenant | `"El recurso solicitado no existe."` |
| `429` | Rate limit excedido (reenvío de emails, etc.) | `"Demasiados intentos. Espera un momento..."` |
| `500` | Error interno inesperado | `"Error interno. Intenta de nuevo."` |
| `502` | Servicio externo caído (Brevo, Google) | `"Error al contactar el servicio externo."` |
| `503` | Base de datos no disponible | `{"status": "db_error"}` (solo en `/health/`) |

> **Nota:** El código `409 Conflict` no se usa actualmente. Los duplicados de código (animal, insumo, herramienta) devuelven `400` con un mensaje descriptivo.

---

## Rate limiting

Los endpoints públicos (los que no piden JWT) están limitados por IP. Los de
negocio no: un usuario autenticado no se topa con esto en uso normal.

| Endpoint | Límite | Dónde se aplica |
|---|---|---|
| `POST /auth/login/` | 10/min | DRF + nginx (5/min) |
| `POST /auth/refresh/` | 10/min | nginx |
| `POST /auth/register/` | 10/hora | DRF |
| `POST /auth/forgot-password/`, `/auth/reset-password/` | 5/hora | DRF |
| `POST /auth/confirm-email/`, `/auth/resend-confirmation/` | 20/hora | DRF |
| `POST /auth/google/` | 20/hora | DRF |
| `POST /waitlist/` | 20/min | nginx (es vista Django, fuera de DRF) |

Al excederlos la respuesta es `429`. Detrás de nginx la IP se toma de la
última entrada de `X-Forwarded-For` (`NUM_PROXIES = 1`), que es la que añade
el proxy y el cliente no puede falsificar.
