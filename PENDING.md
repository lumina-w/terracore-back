# PENDING.md — TerraCore Backend Tasks

## Insumos

### Stock movement system (Entradas / Salidas / Ajuste de stock)

**Business rules:**
- `Editar` → modifies descriptive data of an insumo (name, category, supplier, unit,
  alert minimum). Can also change quantity manually, but this does NOT log a movement.
- `Ajustar stock` → registers an inventory movement. Does not replace the value:
  adds or subtracts and logs the reason.
  - `Entrada` (⬆): adds to stock. Updates "Última compra" date automatically.
    Examples: supplier purchase, unused batch return, warehouse transfer.
  - `Salida` (⬇): subtracts from stock.
    Examples: daily feed, vaccine application, fertilization, expiry, loss.
    System must block the operation if output exceeds available stock (warning, not silent fail).

**Why separate them:**
- Traceability: optional note per movement (e.g. "Compra a Solla, factura #1234")
  creates a movement history, not just a final balance.
- Fewer errors: relative adjustments (+50) are safer than absolute values (220 → 270).
- Reporting: enables entry/exit totals per period, not just current stock.

**Practical rule:** If you're changing WHAT an insumo is → Editar. If you're changing
HOW MUCH there is → Ajustar stock.

**Backend required:**
- `InsumoMovimiento` model: insumo (FK), tipo (entrada/salida), cantidad, motivo (optional),
  fecha, usuario (FK)
- Endpoint POST /insumos/{id}/movimientos/ — registers a movement and updates stock atomically
- Validation: salida cannot exceed stock_actual (return 400 with clear message)
- Endpoint GET /insumos/{id}/movimientos/ — returns movement history for an insumo
- `stock_actual` on the Insumo model should be derived from movements or updated atomically
  on each movement (decide approach at implementation time)

**Frontend pending (post-backend):**
- "Ajustar stock" modal with Entrada/Salida toggle, cantidad, motivo field
- Movement history view per insumo
- Block UI when salida > stock_actual with visible warning

---

## Salud Animal

### Backend gaps — VaccineRecord & Animal

**MODEL (requires migrations):**
- Add `dosis` (DecimalField) to `VaccineRecord`
- Add `unidad` (CharField, choices: ml / cc / ui / g) to `VaccineRecord`
- Add `vacunacion_pendiente` and `recien_nacido` to `Animal.HealthStatus` enum

**SERIALIZER:**
- Add `dosis`, `unidad` to `VaccineRecordSerializer`
- Add nested animal info (`name`, `code`, `type`) to `VaccineRecordSerializer`
  (required for historial and alertas tabs)
- Decide: `result` field not shown in design — keep hidden or drop

**SERVICES:**
- Add full-text search filter (`vaccine_name`, `responsible`, animal `name`/`code`)
- Add `vaccine_name` filter
- Add `responsible` filter

**NEW ENDPOINT — "Por animal" view:**
- Returns animals with computed vaccine summary:
  total count, last `applied_at`, next `expires_at`
- Filterable by `especie`, `health_status`, search (`name`/`code`)
- Can be a new `@action` on `AnimalViewSet` or a separate read-only ViewSet
  annotating from `VaccineRecord`

**LABEL MISMATCHES to align (backend → design):**
- `sano` → Saludable
- `cuarentena` → En cuarentena
- `en_tratamiento` → En tratamiento
- `fallecido` → backend-only, not shown in design (keep but exclude from frontend)
