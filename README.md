# TerraCore • API

> Production-grade Django REST API for agricultural management in Colombia.
> Multi-tenant SaaS backend with tenant isolation (`tenant_id` per field),
> JWT authentication, Google OAuth, email confirmation, password reset,
> animal / crop / inventory / production / health management, facilities, finance,
> subscription billing, notifications (in-app, WhatsApp and Web Push), offline sync,
> analytics, and 3,149 automated tests.
> Deploys to Hostinger VPS via Docker + Nginx.

Last updated: 2026-11-17

[![Frontend Repo](https://img.shields.io/badge/Frontend-repo-lightgrey)](https://github.com/lumina-w/terracore-front)

API reference (staff only: sign in at the admin first): `https://app.terracoreapp.co/api/v1/docs/`.

## Table of Contents

- [Tech Stack](#tech-stack)
- [Features](#features)
- [Quick Start](#quick-start)
- [Environment Variables](#environment-variables)
- [API Reference](#api-reference)
- [Project Structure](#project-structure)
- [Testing](#testing)
- [Deployment](#deployment)
- [Security](#security)
- [License](#license)
- [Contact](#contact)

## Tech Stack

| Layer | Technology |
|-------|-----------|
| **Language** | Python 3.14 |
| **Framework** | Django 6.0 + Django REST Framework 3.18 |
| **Database** | PostgreSQL 16 (production), SQLite in-memory (tests) |
| **Authentication** | JWT via `djangorestframework-simplejwt` 5.5 — access + refresh + rotation + blacklist |
| **Multi-tenancy** | `tenant_id` field isolation — all queries scoped to authenticated tenant |
| **OAuth** | Google OAuth via `google-auth`: access_token validated against Google tokeninfo (`aud` + `email_verified`) |
| **Email** | SMTP via Brevo relay (`smtp-relay.brevo.com:587`): confirmation and password reset |
| **API Docs** | OpenAPI 3 + Swagger UI + ReDoc via `drf-spectacular` |
| **Static Files** | WhiteNoise |
| **Async tasks** | Celery 5.6 + Redis 7 (broker + result backend) |
| **Cache** | Redis 7 through Django's built-in Redis backend (the Celery Redis, another database): DRF throttle counters shared by all workers |
| **Scheduling** | Celery Beat via `django-celery-beat` (billing tasks) + `django-apscheduler` (`manage.py runscheduler`) |
| **Payments** | Wompi (payment sources for the monthly charge, signed event webhook, polling of pending transactions) |
| **Messaging** | WhatsApp Business Cloud API (Meta), alert notifications with per-user opt-in and a signed delivery-status webhook; Web Push (VAPID) to the installed PWA; both sent by Celery tasks |
| **Spreadsheets** | `openpyxl` (read-only, `data_only`) for `.xlsx` imports |
| **WSGI Server** | Gunicorn |
| **Containers** | Docker + Docker Compose |
| **Reverse Proxy** | Nginx (SSL, CORS, rate limiting) |
| **Deployment** | Hostinger VPS + Docker Compose + Let's Encrypt SSL |
| **Testing** | pytest + pytest-django + model-bakery (3,099 passing, 9 xfailed) |

## Features

- **Authentication & Accounts**
  - Email-only custom user model (no username)
  - Registration with email confirmation (token-based)
  - JWT login with token refresh (rotation + blacklist)
  - Password reset via email
  - Google OAuth integration
  - Profile management

- **Multi-tenancy**
  - Tenant isolation via `tenant_id` FK on every operational model
  - All querysets scoped to authenticated tenant — `TenantMiddleware` + DRF filter
  - `tenant_id` extracted from JWT only — never from body or URL

- **Animals Management**: CRUD per tenant, types, codes, health status
- **Crops Management**: CRUD per tenant, same shape as animals; types include Hortalizas
- **Inventory Management**: Supplies & Tools, stock levels, category stats
- **Production Management**: Batch/lot tracking, input/output ratios, cost tracking
- **Health Management**: Vaccine schedules, expired/upcoming alerts
- **Facilities**: Facility CRUD, per-user facility permissions, cap per plan. A facility is mandatory to create records (REST, CSV/Excel import and `/sync/`, `400 facility_required`); older records without one stay editable
- **Notifications**: Event-driven activity feed (post_save signals) and, optionally, WhatsApp and Web Push alerts (explicit opt-in per user, `GET/PATCH /notifications/preferences/`, Celery tasks with retries)
- **Bulk import**: CSV (`records` list) or Excel `.xlsx` (multipart `file`) on animals, crops, supplies, tools, production and health imports
- **User management**: an admin cannot change the role or state of, or delete, another admin (`403`)
- **Dashboard**: Aggregated read-only metrics
- **Finance**: Financial statements (result, cash and balances), lot costs, losses, suppliers, purchases, sales, expenses, payments, workers and work logs; CRUD gated per plan
- **Billing**: License code activation, Wompi subscriptions (payment sources, integrity-signed charges, signed webhook plus polling), trials and scheduled cancellation
- **Exports**: CSV export with a request / approve / reject / consume flow, Profesional and Enterprise only
- **Offline sync**: Batch push/pull endpoint for the mobile client
- **Internal console**: Read-only ops panel, network-restricted

- **API Documentation**
  - Swagger UI at `/api/v1/docs/`
  - ReDoc at `/api/v1/redoc/`
  - OpenAPI 3 schema at `/api/v1/schema/`
  - Staff only (`is_staff`): log in at `/lw-console/` first, or send a staff JWT
  - Assets self-hosted with `drf-spectacular-sidecar` (no CDN); `/internal/` routes are excluded from the schema

## Quick Start

### Prerequisites

- Python 3.14+
- PostgreSQL 16 (or use Docker Compose to spin it up locally)
- Docker & Docker Compose

### 1. Clone and install

```bash
git clone git@github.com:lumina-w/terracore-back.git
cd terracore-back/backend

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install --require-hashes -r requirements/dev.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env — see comments for each variable
```

### 3. Start the local database (Docker)

```bash
# From backend/ (where docker-compose.yml lives):
docker compose up -d db
```

Compose publishes PostgreSQL on host port **5433** (`5433:5432`), so running
`manage.py runserver` outside Docker needs `DB_HOST=localhost` and
`DB_PORT=5433` in `.env`.

Billing tasks (monthly charges, trial expiry, scheduled cancellations) run on
Celery. They are not needed to serve the API, but to exercise them locally:

```bash
docker compose up -d redis
celery -A config worker -l info -Q celery
celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

### 4. Migrate and run

```bash
python manage.py migrate
python manage.py createsuperuser     # optional, admin at /lw-console/ only
python manage.py seed_demo_users     # optional, accounts that can log in through the API
python manage.py runserver
```

`seed_demo_users` creates `admin@demo.com`, `ops@demo.com` and `colab@demo.com`
(one per role) under a shared demo tenant, already active and on a 14-day trial.
A superuser without a tenant cannot log in through `/api/v1/auth/login/`, so use
these accounts to exercise the API. It refuses to run with `DEBUG=False`; pass
`--password` to change the shared password and `--reset` to recreate them.

API: **http://localhost:8000/api/v1/**  
Swagger UI: **http://localhost:8000/api/v1/docs/** (log in at the admin first; it needs `is_staff`)  
Admin: **http://localhost:8000/lw-console/**

### Try it with curl

```bash
# Register
curl -X POST http://localhost:8000/api/v1/auth/register/ \
  -H "Content-Type: application/json" \
  -d '{"email":"you@example.com","password":"StrongPass123!"}'

# Login
ACCESS=$(curl -s -X POST http://localhost:8000/api/v1/auth/login/ \
  -H "Content-Type: application/json" \
  -d '{"email":"you@example.com","password":"StrongPass123!"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['data']['access'])")

# List animals
curl http://localhost:8000/api/v1/animals/ \
  -H "Authorization: Bearer $ACCESS"
```

## Environment Variables

All variables load from `.env` (via `python-decouple`). `.env.example` documents every variable.

| Variable | Required | Description |
|----------|----------|-------------|
| `SECRET_KEY` | Yes | Django secret key (50+ random chars) |
| `DEBUG` | Yes | `True` local, `False` production |
| `ALLOWED_HOSTS` | Yes | Comma-separated host headers |
| `DJANGO_SETTINGS_MODULE` | Yes | e.g. `config.settings.local` |
| `DB_NAME` / `DB_USER` / `DB_PASSWORD` / `DB_HOST` / `DB_PORT` | Yes | PostgreSQL credentials |
| `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | Prod | SMTP credentials |
| `DEFAULT_FROM_EMAIL` / `FRONTEND_URL` | Prod | Sender address + frontend URL for reset links |
| `BREVO_API_KEY` / `BREVO_LIST_ID` | Prod | Waitlist integration |
| `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` | OAuth | Google Cloud Console credentials |
| `GOOGLE_OAUTH_ALLOWED_CLIENT_IDS` | OAuth | Comma-separated client IDs accepted at `/auth/google/`. Empty rejects every Google login |
| `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | Yes | Redis URL. `redis://redis:6379/0` inside compose |
| `CACHE_URL` | No | Redis URL of the shared cache (throttle counters). Defaults to the broker's Redis on database 1; local development and tests use the process memory |
| `WOMPI_PUBLIC_KEY` / `WOMPI_PRIVATE_KEY` / `WOMPI_EVENTS_SECRET` / `WOMPI_BASE_URL` | Prod | Payment gateway keys and webhook signature secret |
| `WOMPI_INTEGRITY_SECRET` | Prod | Wompi integrity secret (`test_integrity_` / `prod_integrity_`), signs every charge. Without it no charge is sent. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) § Wompi payments |
| `WHATSAPP_ENABLED` | No | Master switch for WhatsApp alerts, `False` by default (nothing is sent without it) |
| `WHATSAPP_ACCESS_TOKEN` / `WHATSAPP_PHONE_NUMBER_ID` | WhatsApp | Meta System User token (secret) and the sender number's id |
| `WHATSAPP_API_VERSION` / `WHATSAPP_TEMPLATE_LANGUAGE` / `WHATSAPP_TEMPLATE_DEFAULT` | No | Defaults `v21.0`, `es`, `terracore_alerta`; optional `WHATSAPP_TEMPLATE_<CATEGORY>` overrides. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) § WhatsApp notifications |
| `WHATSAPP_WEBHOOK_VERIFY_TOKEN` / `WHATSAPP_APP_SECRET` | WhatsApp | Verify token of Meta's webhook challenge and App Secret for its `X-Hub-Signature-256`; empty rejects the webhook |
| `WEBPUSH_ENABLED` / `WEBPUSH_VAPID_PUBLIC_KEY` / `WEBPUSH_VAPID_PRIVATE_KEY` / `WEBPUSH_VAPID_SUBJECT` | No | Web Push switch (`False` by default) and VAPID keypair; nothing is sent without them |
| `INTERNAL_COMMERCIAL_API_ENABLED` / `INTERNAL_COMMERCIAL_PUBLIC_KEYS` / `INTERNAL_COMMERCIAL_AUDIENCE` / `INTERNAL_COMMERCIAL_ISSUER` | No | Internal commercial API for Lúmina OS, off by default; keys is a JSON object of key id to PEM public key. See [docs/API.md](docs/API.md) § Internal commercial API |
| `INTERNAL_COMMERCIAL_EDGE` / `CF_ACCESS_TEAM_DOMAIN` / `CF_ACCESS_AUD` / `INTERNAL_COMMERCIAL_HASH_KEY` | No | Network check of that API (`private-network` by default) and the key that hashes logged token ids (defaults to `SECRET_KEY`) |
| `INTERNAL_CATALOG_API_ENABLED` | No | Lets Lúmina OS edit the product catalog at `/internal/catalog/v1/` (off by default; same keys and edge as the commercial API). `/api/v1/public/*` is always served. See [docs/API.md](docs/API.md) § Product catalog |
| `APP_NAME` / `SUPPORT_EMAIL` / `CATALOG_PRODUCT_SLUG` / `CATALOG_DOCS_URL` | No | Product name and the values the catalog's product record starts with |
| `CATALOG_REBUILD_WEBHOOK_URLS` | No | Comma-separated HTTPS deploy hooks called once per burst of catalog edits |
| `PRIVATE_MEDIA_ROOT` | No | Directory of identity documents sent for verification (default `backend/private_media`, never served) |

## API Reference

All endpoints prefixed with `/api/v1/`. Authenticated endpoints require:

```
Authorization: Bearer <access_token>
```

Tokens: 24 h access / 180 day refresh (rotation + blacklist enabled; each refresh returns a new 180-day token).

Error responses always contain `{"detail": "Mensaje en español."}` at minimum.
Field-level errors add `"errors": {"campo": ["msg"]}`. Business context (stock, plan limits) adds extra keys at the same level.

Full error contract in [docs/API.md § Response Format](docs/API.md) and Swagger at `/api/v1/docs/`.

### Auth — `/api/v1/auth/`

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `POST` | `/register/` | No | Register + send confirmation email |
| `POST` | `/login/` | No | Login — returns access + refresh |
| `POST` | `/login-locations/` | Yes | Record the approximate location the user authorized at login |
| `POST` | `/refresh/` | No | Rotate refresh token |
| `POST` | `/logout/` | Yes | Blacklist refresh token |
| `POST` | `/forgot-password/` | No | Send password reset email |
| `POST` | `/reset-password/` | No | Confirm password reset |
| `POST` | `/confirm-email/` | No | Verify email from link |
| `GET/PATCH` | `/users/me/` | Yes | Authenticated user profile |
| `POST/DELETE` | `/users/me/avatar/` | Yes | Upload (re-encoded to WEBP) or remove own profile photo |
| `POST` | `/users/me/change-password/` | Yes | Change own password |
| `GET/POST` | `/users/` | Yes | List / invite users of the tenant |
| `GET/PATCH/DELETE` | `/users/{id}/` | Yes | Manage a user of the tenant |
| `POST` | `/users/{id}/reset-password/` | Yes | Admin-triggered password reset |
| `GET/POST` | `/companies/` | Yes | Tenant company data |
| `GET/POST` | `/verification/` | Yes | Optional identity and NIT verification (admin), reviewed by staff |
| `POST` | `/google/` | No | Google OAuth |
| `POST` | `/resend-confirmation/` | No | Re-send confirmation email |

### Animals — `/api/v1/animals/`

Standard CRUD: `GET /`, `POST /`, `GET /{id}/`, `PATCH /{id}/`, `DELETE /{id}/`

### Crops: `/api/v1/crops/`

Same shape as animals, plus `POST /import/`. `type` is the crop category (`cereales`,
`leguminosas`, `hortalizas`, `frutales`, `raices`, `oleaginosas`, `bebidas`, `azucareros`,
`forrajeros`, `fibra`, `aromaticas`, `ornamentales` or `otro`); `name` and `location` are free text.

### Bulk import: `POST .../import/`

Animals, crops, supplies, tools, production batches and vaccines accept `{"records": [...]}`
(JSON, the client reads the CSV) or an `.xlsx` workbook as `multipart/form-data` in the `file`
field (5 MB, 5000 rows, 50 columns; `.xls` and `.xlsm` are refused). Imports of facility-scoped
modules also take `facility` at the body root. Details in [docs/API.md](docs/API.md) §
Importación desde Excel and § Sede obligatoria.

### Inventory — `/api/v1/inventory/`

- Supplies: `GET/POST /supplies/`, `GET/PATCH/DELETE /supplies/{id}/`, `GET /supplies/stats/`
- Tools: `GET/POST /tools/`, `GET/PATCH/DELETE /tools/{id}/`

### Production — `/api/v1/production/`

Standard CRUD on batches (`/batches/`, plus `bulk-delete/`, `import/` and `{id}/void/`), and
`GET/POST /movements/`, `DELETE /movements/{id}/` for stock exits and adjustments of a batch.

### Health — `/api/v1/health/`

Vaccines: `GET/POST /vaccines/`, `GET/PATCH/DELETE /vaccines/{id}/`

This is the only vaccination API. A parallel subsystem (`Vacuna`,
`RegistroVacunacion`, `DosisVacunacion`) used to answer under
`/api/v1/salud-animal/`, but nothing consumed it: its routes, viewsets,
serializers, signal receivers and tests were removed. Only the models, their
tables and their migrations remain, untouched.

### Facilities: `/api/v1/facilities/`

Standard CRUD on facilities, plus `GET/POST /permissions/` and
`GET/PATCH/DELETE /permissions/{id}/` for per-user facility access, and `/locations/` (the
location catalog of each facility).

### Finance: `/api/v1/finance/`

- `GET /summary/`: aggregated financial summary; `GET /summary/detail/?figure=`: the records behind one figure
- `GET /statements/range/`, `GET /crop-profitability/`, `GET /animal-profitability/`
- CRUD on `/statements/`, `/batch-costs/`, `/suppliers/`, `/purchases/`, `/losses/`, `/sales/`,
  `/expenses/`, `/payments/`, `/workers/`, `/work-logs/`

Write access is gated per subscription plan.

### Billing: `/api/v1/billing/`

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/status/` | Yes | Tenant billing status, plan and trial |
| `POST` | `/activate/` | Yes | Activate license code |
| `GET/POST/DELETE` | `/payment-method/` | Yes | Card on file (Wompi payment source) |
| `GET` | `/payments/` | Yes | Payment history |
| `POST` | `/cancel/` | Yes | Schedule cancellation (effective in 30 days) |
| `POST` | `/webhook/` | No | Wompi event webhook (signature-verified) |

### Exports: `/api/v1/exports/`

`POST /request/`, `GET /check/`, `POST /{id}/approve/`, `POST /{id}/reject/`,
`POST /{id}/consume/`. Gated per plan.

### Other

| Path | Auth | Description |
|------|:----:|-------------|
| `GET /notifications/` | Yes | Paginated activity feed |
| `GET /notifications/recent/` | Yes | Last 10 activity events |
| `POST /notifications/read/` | Yes | Mark notifications as read |
| `GET/PATCH /notifications/preferences/` | Yes | Own WhatsApp and Web Push opt-in and categories (see docs/API.md) |
| `POST /notifications/webpush/subscribe/`, `/webpush/unsubscribe/` | Yes | Register or remove this browser's Web Push subscription |
| `GET/POST /notifications/whatsapp/webhook/` | No | Meta delivery-status webhook (signature-verified) |
| `GET /dashboard/` | Yes | Aggregated metrics |
| `POST /sync/` | Yes | Offline batch sync for the mobile client |
| `GET /health/` | No | DB health check |
| `POST /waitlist/` | No | Waitlist signup (Brevo) |

## Project Structure

```
terracore-back/
├── backend/                    # Django project root
│   ├── accounts/               # Custom user, JWT auth, OAuth, profile
│   ├── animals/                # Animal management
│   ├── billing/                # Plans, trials, Wompi subscriptions + webhook
│   ├── config/
│   │   ├── celery.py           # Celery app + beat schedule wiring
│   │   ├── settings/
│   │   │   ├── base.py         # Shared settings
│   │   │   ├── local.py        # DEBUG=True, local PostgreSQL
│   │   │   ├── production.py   # HSTS, secure cookies, proxy SSL
│   │   │   ├── staging.py      # Same as production.py, stg.terracoreapp.co origin
│   │   │   ├── ci.py           # CI: PostgreSQL service, checks + pytest
│   │   │   └── test.py         # SQLite in-memory, logging disabled
│   │   ├── urls.py
│   │   ├── api_router.py       # DRF router
│   │   └── wsgi.py
│   ├── console/                # Internal read-only ops panel
│   ├── crops/                  # Crop management (same pattern as animals)
│   ├── core/                   # Tenant model, middleware, permissions, audit, spreadsheet (.xlsx) reader
│   ├── dashboard/              # Aggregated metrics (read-only)
│   ├── exports/                # CSV export request/approve/consume flow
│   ├── facilities/             # Facilities + per-user facility permissions
│   ├── finance/                # Statements, ledger, lot costs, losses, suppliers, purchases, sales, expenses, payments, personnel
│   ├── health/                 # Vaccine schedules + alerts
│   ├── inventory/              # Supplies + tools
│   ├── notifications/          # Activity feed (post_save signals) + WhatsApp and Web Push alerts, preferences
│   ├── production/             # Batch/lot tracking
│   ├── sync/                   # Offline sync for the mobile client
│   ├── tests/                  # Integration test suite
│   ├── requirements/
│   │   ├── base.in / base.txt  # runtime deps; base.txt is the hashed pip-compile lockfile
│   │   └── dev.in / dev.txt    # tests and tooling on top of base (dev image stage)
│   ├── docker-compose.yml      # Local dev (db + web + redis + celery)
│   ├── docker-compose.prod.yml # Production (db, web, scheduler, nginx,
│   │                           #             redis, celery, celery-beat)
│   ├── docker-compose.stg.yml  # Staging, isolated network/volumes/containers
│   ├── Dockerfile (stages deps/dev/build/runtime) / Dockerfile.nginx
│   └── manage.py
├── docs/
│   ├── API.md
│   ├── DEPLOYMENT.md
│   ├── PRODUCTION_READINESS.md
│   └── roadmap.md
├── agents.md                   # Rules of conduct for the coding agent
├── ops/
│   ├── backup-all.sh           # cron entry point: db + media
│   ├── backup-pg.sh            # pg_dump, 7 daily / 4 weekly
│   ├── backup-media.sh         # media_data volume tar
│   ├── install-cron.sh         # idempotent crontab installer
│   └── restore-pg.sh
├── .env.example
├── .github/workflows/
│   ├── commit-lint.yml         # push to any branch: commitlint on the pushed
│   │                           # commits (.commitlintrc.json)
│   ├── pr-title.yml            # pull_request: PR title against .commitlintrc.json
│   ├── ci.yml                  # pull_request only: lint (ruff + black), Django
│   │                           # check, pending-migration check, pytest, docker
│   │                           # build validation, gitleaks
│   ├── promote-dev-to-stg.yml  # daily dev -> stg PR, merged once required checks
│   │                           # pass (as the lumina-w-automerge App)
│   ├── delete-merged-branches.yml  # every 12h: delete branches of PRs merged into dev
│   ├── automerge-dev.yml       # every non-draft PR into dev except Dependabot's gets
│   │                           # merge-commit auto-merge armed; required checks gate it
│   ├── cd-staging.yml          # push to stg: image job (build, Trivy scan,
│   │                           # push to GHCR), then deploy job (terracore-vps
│   │                           # runner, deploy-stg.sh <digest>)
│   ├── cd-production.yml       # push to main: same two jobs, deploy.sh <digest>
│   └── deploy-on-dispatch.yml  # repository_dispatch from terracore-front:
│                               # writes the received digest into FRONT_IMAGE_TAG(_STG)
│                               # and runs docker compose up -d for that stack.
│                               # workflow_dispatch re-applies a digest by hand
└── README.md
```

### Per-app layout (mandatory)

- `models.py` — DB schema
- `serializers.py` — validation + serialization (no business logic)
- `views.py` — orchestration only (calls services)
- `services.py` — all business logic
- `urls.py` — routes
- `admin.py` — admin registration

**Rule:** Views → Services → Models. No logic in views or serializers.

## Testing

```bash
cd backend
pytest --tb=short -q          # run all tests
pytest tests/test_roles.py -v # single file
```

Linting runs from the repo root, where `pyproject.toml` lives:

```bash
ruff check .
black --check .
```

CI runs both, but with `continue-on-error: true`: they report and never fail
the build. The codebase predates the config and still carries a backlog, so
gating on them would block every PR on unrelated churn. Only pytest, the
Django system check and the pending-migration check are blocking.

### Test breakdown

3,149 tests collected across 135 files in `backend/tests/` (2026-11-17). None is
skipped unconditionally any more: the tests of the removed `salud-animal` subsystem went with it. The full suite
needs Python 3.14. The largest files, by number of `test_` functions (parametrized cases
make the total larger):

| File | Test functions | Coverage |
|------|-------|----------|
| `test_finance.py` | 65 | Statements, lot costs, losses, purchases |
| `test_sync_modules.py` | 64 | Offline sync of every module |
| `test_animals.py` | 64 | Animal CRUD, bulk import |
| `test_billing.py` | 59 | Plans, license codes, subscriptions |
| `test_billing_payment_source.py` | 59 | Wompi payment sources, card registration, charges |
| `test_production.py` | 56 | Batch CRUD, metrics |
| `test_batch_stock_lifecycle.py` | 56 | Batch stock on edit, void and delete |
| `test_health.py` | 54 | Vaccine CRUD, alerts |
| `test_statement_facility_history.py` | 48 | Statements per facility |
| `test_inventory.py` | 46 | Supplies/tools CRUD, stats |
| `test_roles.py` | 45 | Role-based permissions |

Newer suites: `test_facility_mandatory.py` (mandatory facility), `test_xlsx_import.py` (Excel
import), `test_admin_peer_guard.py` (admin cannot modify another admin) and
`test_whatsapp_notifications.py` (WhatsApp preferences and sending).

Regenerate the counts with:

```bash
pytest --collect-only -q | grep "::" | sed 's/::.*//' | sort | uniq -c | sort -rn
```

## Deployment

| Component | State |
|-----------|-------|
| Backend API | Live on Hostinger VPS (`77.37.49.224`) |
| Frontend | Live — served via Nginx on same VPS |
| SSL | Let's Encrypt (auto-renewed) |

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for full guide.

**Health check:** `curl https://terracoreapp.co/api/v1/health/`

**Quick deploy (from VPS):**

The backend image is built by CD Production and pulled on the VPS by digest; it is
not built there. `deploy.sh` pulls it, dumps the database, migrates, records the digest
in `backend/.env` and checks the health endpoint:

```bash
cd <repo-clone>   # /opt/terracore/production on the current VPS
bash deploy.sh                    # redeploy the digest recorded in backend/.env
bash deploy.sh sha256:<digest>    # deploy the image of a CD Production run (also a rollback)
```

## Security

- **Auth:** JWT access + refresh + blacklist
- **Multi-tenancy:** `TenantMiddleware` + DRF filter — all queries tenant-scoped
- **Rate limiting:** DRF throttling, counted in Redis so every gunicorn worker shares one count
- **CORS:** Whitelist per environment
- **Headers:** HSTS + `X-Content-Type-Options` + XSS filter (production)
- **SSL/TLS:** Let's Encrypt (auto-renewed)
- **Secrets:** Environment variables only — never committed
- **Email confirmation:** Token-based with expiry
- **Password reset:** Token-based with expiry + email ownership check

## License

**Proprietary © 2026 Lúmina W S.A.S. All rights reserved.**

TerraCore is proprietary software owned by Lúmina W S.A.S and is licensed on a
subscription basis. No permission is granted to copy, modify, redistribute,
sublicense, or contribute without explicit written authorization.
See [LICENSE](./LICENSE) for details.

## Contact

**Lúmina W S.A.S**

- Email: contact@luminaw.co
- Website: [luminaw.co](https://luminaw.co)
