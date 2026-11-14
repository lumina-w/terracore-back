# Roadmap (terracore-back)

Last updated: 2026-11-12

Items for this repo, from the product owner's decisions of 2026-10-03.
The product-wide roadmap, with the full description of each item, lives in
`terracore-docs` (`docs/roadmap-*.md`). This file only lists what changes here.

## Done (2026-10-04, in dev, pending promotion to stg/main)

- **An admin cannot modify another admin.** `PATCH /auth/users/{id}/` refuses to change the `role` or
  `is_active` of another admin and `DELETE` refuses to remove one (`403`, "No puedes modificar ni eliminar
  a otro administrador."). The rest of that admin's fields stay editable. See `docs/API.md`.
- **A facility is mandatory to create.** Animals, crops, batches, supplies, tools, purchases and losses
  are refused without a facility (`400 facility_required`) by REST, CSV/Excel import and the `/sync/`
  push (`PermittedFacilityField`). Records created before the rule stay readable and editable; vaccines
  (the animal's facility) and suppliers (company-wide) are excluded. Imports accept `facility` at the body
  root. Matching client guard and first-login guide in `terracore-front`. See `docs/API.md § Sede
  obligatoria`.
- **Import from Excel (.xlsx) besides CSV.** The `POST .../import/` of animals, crops, supplies, tools,
  production and health accept the workbook as `multipart/form-data` in `file` (`core/spreadsheet.py`,
  `openpyxl`), with the same row validation as `records`. `terracore-front` reads the workbook in the
  browser and keeps sending `records`.
- **Hortalizas crop type** (`crops` migration `0002_add_hortalizas_crop_type`).
- **WhatsApp notifications (Cloud API).** Alerts also go out by WhatsApp to users who opted in
  (`GET/PATCH /api/v1/notifications/preferences/`, migration `notifications 0007`, Celery task with
  retries, `WHATSAPP_*` variables, off by default). Building is done; the Meta setup is pending (below).
- **Semilla has no CSV export.** Enforced by the client; the `/exports/` endpoints already required
  Profesional or Enterprise.
- **Offline production batch.** Client-side change in `terracore-front`: the supplies are discounted on
  the device and confirmed by `/sync/`, which consumes them once on the server.
- **Device (Web Push) notifications of the PWA verified: they do not exist.** Nothing to change in this
  repo (see Pending).

## Done (2026-11-12, in dev, pending promotion to stg/main)

- **The server owns the stock of a batch for its whole life.** Editing `supplies_used` applies the
  difference per supply (returns what went down or out, consumes what went up or in) and deleting the
  batch (DELETE, `bulk-delete` and the delete that arrives through `/sync/`) returns everything it had
  consumed, in the same transaction as the batch write and without moving anything twice when a write is
  repeated. `terracore-front` stops adjusting supplies by hand after an edit, so both repos ship in the
  same promotion: a front from before the change that edits the supplies of a synced batch against this
  backend still adjusts by hand and counts that edit twice. See `docs/API.md § Editar y borrar: el stock
  sigue al lote`.

## Pending

- **Meta WhatsApp setup by the owner.** Business verification, phone number, System User token and the
  approved `terracore_alerta` template; checklist in `docs/DEPLOYMENT.md § WhatsApp notifications`.
  Until it is done and `WHATSAPP_ENABLED=True`, nothing is sent.
- **Device (Web Push) notifications of the installed PWA.** Do not exist yet (no `push` handler in the
  front's service worker, no backend support). Separate task, about 3 to 5 days.
- **Meta delivery-status webhook** (delivered, read, failed). Not built.
- **`POST /production/batches/import/` does not consume supplies.** Its rows are saved as they come. The
  client only sends free-text lines there, which move no stock, but a row sent with a `supply_id` is
  stored as if it had been consumed: deleting or editing that batch later would return stock that never
  left. Either consume on import or drop `supply_id` from imported lines.
- **Excel header formats differ between front and back.** The backend's direct `.xlsx` upload reads API
  field names as headers, while the front converts the sheet to the CSV columns of its own templates and
  sends `records`. Align them before the direct upload is used by a client.
- **Size and row limits are duplicated by hand** (5 MB, 50 MB unzipped, 5000 rows, 50 columns) in
  `core/spreadsheet.py` and in `terracore-front` `src/lib/importFile.ts`. Change both together.
- **Stale docstring in `notifications/tasks.py`.** It still says the last WhatsApp retry waits 16 minutes;
  the code backs off 1, 2, 4, 8 and 15 minutes (capped at 900 s). Fix the text with the next change to that file.
- **Supply name unique per facility.** `terracore-front` refuses an Insumos name already used in the same
  facility (form and CSV), because Producción and Salud animal link a supply by name. `Supply` has no such
  constraint, so the API and `/sync/` still accept a repeat. Add it (live rows only) when the rule is confirmed.
