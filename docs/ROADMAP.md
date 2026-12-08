# Roadmap (terracore-back)

Last updated: 2026-12-07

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
- **Device (Web Push) notifications of the PWA verified: they did not exist.** Built later (see Done
  2026-11-15).

## Done (2026-11-12, in dev, pending promotion to stg/main)

- **The server owns the stock of a batch for its whole life.** Editing `supplies_used` applies the
  difference per supply (returns what went down or out, consumes what went up or in) and deleting the
  batch (DELETE, `bulk-delete` and the delete that arrives through `/sync/`) returns everything it had
  consumed, in the same transaction as the batch write and without moving anything twice when a write is
  repeated. `terracore-front` stops adjusting supplies by hand after an edit, so both repos ship in the
  same promotion: a front from before the change that edits the supplies of a synced batch against this
  backend still adjusts by hand and counts that edit twice. See `docs/API.md § Editar y borrar: el stock
  sigue al lote`.
- **The server discounts the dose of a vaccination.** Creating a `VaccineRecord` (REST or `/sync/`)
  takes the applied dose from the `Vacuna` supply named like the vaccine, in the same transaction, keeps
  on the record what it took (`dose_supply`, `dose_quantity_used`, migration `health 0014`) and says so
  in `dose_decreased` (in `warnings` for a push); deleting the record gives it back. Never the same
  supply twice, and no stock for the dose does not block the record. `terracore-front` stops discounting
  the dose from the browser, so both repos ship in the same promotion, backend first: a front from
  before the change against this backend discounts the dose twice (also what it left queued in its
  outbox), and the new front against the old backend discounts it nowhere. See `docs/API.md § Descuento
  de la dosis`.
- **Next-dose reminders run on `VaccineRecord`.** The two scheduled jobs (`vacuna_hoy` at 22:00,
  `vacuna_vencida` at 00:01) read the next dose of the vaccine records instead of the retired
  `DosisVacunacion`, which nothing wrote, so they never fired. The overdue one repeats every day while
  the next dose is not marked as applied (owner's decision, policy in
  `notifications.services._vencidas_ya_avisadas`). See `docs/API.md § Notifications`.
- **The next dose cannot be earlier than the application date** (`errors.expires_at`), by REST, import
  and `/sync/`; a record that already breaks the rule stays editable until one of its dates changes.
- **The retired vaccination subsystem has no code left.** The unrouted viewsets, serializers, service
  filters, signal receivers and tests of `Vacuna` / `RegistroVacunacion` / `DosisVacunacion` are gone.
  The three models, their tables and their migrations stay (see Pending).

## Done (2026-11-15)

- **`POST /production/batches/import/` strips `supply_id` from imported lines.** `resolve_import_origin` in
  `production/services.py` removes `supply_id` and `unit_cost` from `supplies_used` items on imported historical
  batches so deleting, voiding or editing an imported batch later never returns stock that never left inventory.
- **Supply name unique per facility (`supply_facility_name_live_uniq`).** `Supply` now enforces uniqueness per
  `(tenant, facility)` across live rows (`inventory` migration `0018_supply_facility_name_live_uniq`), and
  `SupplySerializer.validate` rejects case-, accent- and whitespace-insensitive duplicates on REST, `/import/` and
  `/sync/`.
- **Meta WhatsApp delivery-status webhook.** `GET/POST /api/v1/notifications/whatsapp/webhook/` verifies Meta's
  subscription challenge (`WHATSAPP_WEBHOOK_VERIFY_TOKEN`) and `X-Hub-Signature-256` HMAC-SHA256 signature
  (`WHATSAPP_APP_SECRET`, failing closed when unset), and advances `Notification.whatsapp_status` (`sent`,
  `delivered`, `read`, `failed`) monotonically by `whatsapp_message_id` (`notifications` migration `0009`).
- **Docstring in `notifications/tasks.py` updated** to reflect the 1, 2, 4, 8 and 15 min (900 s cap) retry backoff.
- **Direct `.xlsx` upload accepts Spanish template headers.** `core/spreadsheet.py` maps the Spanish column headers
  of the frontend templates (and Spanish choice labels / facility names) to API field names, alongside direct API
  field names.
- **Spreadsheet size and row limits cross-referenced** between `core/spreadsheet.py` and `terracore-front`
  `src/lib/importFile.ts`.
- **Device (Web Push) notifications of the installed PWA.** Implemented in `notifications/webpush.py` (RFC 8291
  `aes128gcm` payload encryption and RFC 8292 VAPID `ES256` signing using `cryptography` and `PyJWT`), model
  `WebPushSubscription` (`notifications` migration `0010_webpush_notifications`), endpoints
  `POST /api/v1/notifications/webpush/subscribe/` and `POST /api/v1/notifications/webpush/unsubscribe/`, and Celery
  task `notifications.tasks.send_webpush_notification` (prunes `404`/`410` subscriptions and retries `429`/`5xx`).

## Done (2026-12-07, refactor/adopt-path-standard)

- **Path standard of engineering-standards adopted.** `.github/workflows/paths.yml` calls
  `shared-no-parent-paths.yml` on every PR. Python imports are absolute from the Django root (`backend/`) and ruff
  bans relative ones (`TID`, `ban-relative-imports = "all"` in `pyproject.toml`). `backend/Makefile` reads `.env`
  from `$(dir $(CURDIR))` and `deploy/tests/runner/terracore-deploy.test.sh` derives its root from its own
  directory. Test inputs that climb out of a directory carry an `allow-parent-path` comment.

## Pending

- **Meta WhatsApp & Web Push VAPID setup by the owner.** Business verification, phone number, System User token,
  webhook subscription, approved `terracore_alerta` template and VAPID keypair (`WEBPUSH_*`); checklist in
  `docs/DEPLOYMENT.md § WhatsApp notifications`. Until it is done and `WHATSAPP_ENABLED=True` / `WEBPUSH_ENABLED=True`,
  nothing is sent.
- **Drop the `Vacuna`, `RegistroVacunacion` and `DosisVacunacion` tables.** Only the models and their
  migrations remain. Owner's decision: it needs a row count from production first (`SELECT count(*)` on
  `vacunas`, `registros_vacunacion` and `dosis_vacunacion`). `Notification.Type.DOSIS_COMPLETADA` stays as
  a choice for old rows; nothing emits it.
- **Volume of the daily overdue reminder.** One `vacuna_vencida` per overdue record, per recipient, per
  day, in the app and by WhatsApp for whoever opted in, with no age limit. A history import with past
  next-dose dates left as "No" turns every row into a daily reminder. A daily digest per facility, or a
  cap, is a product decision still open.
- **The Alerts tab, the Panel and `?expired=true` still count records of deleted or exited animals.**
  Only the reminders leave them out (`Animal.in_herd_q`). Aligning the listing is a visible change.

## Planned: shared product catalog

- Integrate TerraCore with the central product catalog once its service and ownership are defined. Keep published plan prices, billing intervals, limits and feature availability aligned with backend enforcement and Wompi charges; isolate environments and verify prices server-side at checkout. Define secure publication, outage and stale-data behavior, rollback and auditability before implementation.
