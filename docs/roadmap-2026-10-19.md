# Roadmap (terracore-back)

Last updated: 2026-10-19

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

## Pending

- **Meta WhatsApp setup by the owner.** Business verification, phone number, System User token and the
  approved `terracore_alerta` template; checklist in `docs/DEPLOYMENT.md § WhatsApp notifications`.
  Until it is done and `WHATSAPP_ENABLED=True`, nothing is sent.
- **Device (Web Push) notifications of the installed PWA.** Do not exist yet (no `push` handler in the
  front's service worker, no backend support). Separate task, about 3 to 5 days.
- **Meta delivery-status webhook** (delivered, read, failed). Not built.
- **The server does not revert stock when an already-synced batch is edited or deleted.** Creating a batch
  consumes the supplies once (`_consume_batch_supplies`); a later edit or delete does not recompute or
  return that consumption.
- **Excel header formats differ between front and back.** The backend's direct `.xlsx` upload reads API
  field names as headers, while the front converts the sheet to the CSV columns of its own templates and
  sends `records`. Align them before the direct upload is used by a client.
- **Size and row limits are duplicated by hand** (5 MB, 50 MB unzipped, 5000 rows, 50 columns) in
  `core/spreadsheet.py` and in `terracore-front` `src/lib/importFile.ts`. Change both together.
- **Stale docstring in `notifications/tasks.py`.** It still says the last WhatsApp retry waits 16 minutes;
  the code backs off 1, 2, 4, 8 and 15 minutes (capped at 900 s). Fix the text with the next change to that file.

## Later / scope decision pending

- [ ] **Cattle reproductive control.** Track the age of heifers to know when they are ready for service with the bull, plus the associated reproductive control. Does not exist today: `Animal` has no sex, category, reproductive status, service, gestation, calving or sire/dam fields, there is no age field or filter, and no notification uses `birth_date` as a trigger (`dev` `c9d858f5`). No committed date.
- [ ] **More crop types.** Extend the available crop types with the highest-production ones in Colombia (the concrete list is still to be defined). Today `Crop.type` only admits plátano, cacao, maíz, café, hortalizas and otro (`dev` `c9d858f5`), so crops such as yuca or maracuyá only fit in "otro". No committed date.
