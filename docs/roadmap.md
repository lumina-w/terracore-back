# Roadmap

Pending work on this repository. Each item says what is missing and who it depends on; a closed item is deleted (its history stays in git and the pull requests).

## Contents

<!-- toc -->
- [Product](#product)
- [Owner operations](#owner-operations)
- [Backend work](#backend-work)
- [AI assistant (pending)](#ai-assistant-pending)
- [Engineering standards adoption (audit 2026-12-07)](#engineering-standards-adoption-audit-2026-12-07)
  - [Repo settings and metadata](#repo-settings-and-metadata)
  - [1. Agent and git flow text](#1-agent-and-git-flow-text)
  - [2. Enforcement layers](#2-enforcement-layers)
  - [4. Pull request flow into dev](#4-pull-request-flow-into-dev)
  - [5. Promotion and release](#5-promotion-and-release)
  - [6. Delivery](#6-delivery)
  - [7. Container dependencies](#7-container-dependencies)
  - [8. AI agents](#8-ai-agents)
  - [10. Environment and API reference](#10-environment-and-api-reference)
  - [Documentation standard](#documentation-standard)
  - [Security testing](#security-testing)
<!-- tocstop -->

## Product

Product-wide items with no single repository: business decisions, pricing and owner decisions. Internal roadmap: nothing listed here is announced publicly as available (the customer offer is in `commercial`, "Offer"). The documents cited by name (`open-findings`, `commercial`, `product`, `data-model`) live in `lumina-w/luminaw-os-back`, `docs/products/terracore/`.

- [ ] **14-day free trial**: document and decide when the temporary 14-day free trial is retired. Commercial decision, no date (owner's decision, 2026-10-03; see `commercial`, "Offer"). Depends on: the owner.
- [ ] **Open business decisions of the audit**: see "Product decisions" in `open-findings`. Depends on: the owner.
- [ ] **Realistic seed data and final legal checklist** before a demo or sale. Depends on: the owner.
- [ ] **Not available, do not announce as available**: custom management reports, integrations API, DIAN/NIIF base.
- [ ] **Out of the MVP scope**: financial forecasting, full electronic invoicing, multi-currency, automated PDF reports.
- [ ] **Shared product catalog**: integrate TerraCore with the central product catalog once its service and ownership are defined.
  - Keep published plan prices, billing intervals, limits and feature availability aligned with backend enforcement and Wompi charges.
  - Isolate environments and verify prices server-side at checkout.
  - Define secure publication, outage and stale-data behavior, rollback and auditability before implementation.
- [ ] **Verify on stg what the audit left [NOT VERIFIED]**: the 47-flow smoke test and the 610 flows (see `open-findings`). Start by confirming that the current front is deployed on stg and that the nginx CSP lets a card be saved with Wompi. Depends on: the owner.
- [ ] **Open decision: vaccines without the Veterinarian position**: let an Administrator register vaccines without the Veterinarian position. Today only the Veterinarian position can, and the guide invites the user to contact the team (`product`, Animal health). Repos: `terracore-back` and `terracore-front`, if decided. Owner's decision, 2026-10-03: stays open.
- [ ] **Open decision: cap or daily digest for the overdue vaccine reminder**. One `vacuna_vencida` goes out per overdue record, per recipient, per day, in the app and by WhatsApp for whoever opted in, with no limit. A history import with past next-dose dates left as "No" turns every row into a daily reminder. See `open-findings`, "Vaccine reminders". Depends on: the owner.
- [ ] **Open decisions of the Wompi charge**: the 300-second anti-replay window against webhook retries, 401 and 422 errors treated as our own failure, 3-D Secure and JWE tokenization. See `open-findings`, High priority. Depends on: the owner.

## Owner operations

Server, account and secret tasks that agents cannot do or verify (the VPS and repository secrets are not readable).

- [ ] **Brevo**: authorize the VPS IP (`77.37.49.224`) in Brevo or turn off the IP block. Until then SMTP answers 525 "Unauthorized IP" (reported by the owner in the VPS session, [NOT VERIFIED] in code) and every invitation or access resend fails with 400 `invitation_email_failed`. Depends on: the owner.
- [ ] **Old vaccination tables, production row count**: count the rows of the three tables of the retired vaccination subsystem (`SELECT count(*)` on `vacunas`, `registros_vacunacion` and `dosis_vacunacion`) to decide whether the models and tables are dropped (see "Backend work"). Depends on: the owner.
- [ ] **Wompi `WOMPI_INTEGRITY_SECRET`**: define it on the VPS (`.env` and `.env.stg`). The new charge (#282) needs it: without that secret no charge is sent. Depends on: the owner.
- [ ] **Wompi sandbox**: run the checklist of `docs/PRODUCTION_READINESS.md` in the sandbox (nothing of the new charge has run against Wompi) and count the older cards: rows of `payment_methods` without a payment source cannot be charged and those customers must enter their card again. Depends on: the owner.
- [ ] **Redis broker**: confirm that `CELERY_BROKER_URL` on the VPS points to the `redis` service. The rate-limit counters live there (since #282) and fail closed: while Redis does not answer, a rate-limited endpoint (login included) answers 500. Depends on: the owner.
- [ ] **Web Push VAPID keys**: generate the VAPID keypair and load `WEBPUSH_*` on the VPS; nothing is sent without `WEBPUSH_ENABLED=True` (`backend/config/settings/base.py`). Depends on: the owner.
- [ ] **WhatsApp integration** (blocked by business verification in Meta). Sending, preferences and the delivery webhook are built, but production waits for business and phone number verification in Meta Business (the business is not incorporated yet). Meanwhile the option stays disabled in the front and in-app plus Web Push notifications are used. Depends on: the owner.
  - Verify the business and the number in Meta Business, System User token and webhook subscription.
  - Approve and activate the templates (`terracore_alerta` and per module).
  - Load `WHATSAPP_*` on the VPS and set `WHATSAPP_ENABLED=True`; checklist in `docs/DEPLOYMENT.md`, "WhatsApp notifications".
  - Update the Habeas Data text and register a payment method in Meta.
- [ ] **`SELLABLE_PLANS`**: when Profesional or Enterprise open for sale, widen `SELLABLE_PLANS` in the production `.env` (default `semilla`); until then redeeming licenses of those plans is refused and the app hides their offers. Depends on: the owner.
- [ ] **Required checks**: confirm that branch protection on `dev`, `stg` and `main` requires the `ci / ...` names documented in `CLAUDE.md` (`ci / Lint & test (pytest)`, `ci / Docker build (backend)`, `ci / gate`) and `pr-title / PR title (Conventional Commits)`; with the old bare names the check never resolves. Real branch protection state not verified (needs the owner's admin access). Depends on: the owner.
- [ ] **Re-register the `terracore-vps` deploy runner** with `register-deploy-runner.sh --reconfigure` (user `terracore-runner`, `/opt/actions-runner/terracore-deploy`). Depends on: the owner.
- [ ] **Replace the old `/root/register-deploy-runner.sh`** on the VPS with the engineering-standards copy. Depends on: the owner (root SSH is closed).
- [ ] **Delete the old deploy SSH keys**: the repository secrets `HOSTINGER_SSH_KEY` and `HOSTINGER_SSH_KEY_STG` and their public keys in `~deploy/.ssh/authorized_keys` on the VPS. Deploys already run through the `terracore-vps` runner, so they are unused. Recorded on 2026-12-05; not verified since 2026-12-05. Depends on: the owner.
- [ ] **Real certificate for stg**: `stg.terracoreapp.co` (port 2053) serves a self-signed origin certificate, so its Cloudflare zone cannot use SSL mode "Full (strict)" until it gets a real certificate. Recorded on 2026-12-05; not verified since 2026-12-05. Depends on: the owner.

## Backend work

- [ ] **Import decimals**: the decimal comma of the animal weight was fixed (front #250), but the decimal defects of the other amounts remain (`open-findings`, "CSV import corrupts numbers silently"). Repos: `terracore-back` and `terracore-front`.
- [ ] **Open [CRITICAL] items of the 2026-10-02 audit** (list and detail in `open-findings`, High priority):
  - Unconfirmed accounts (decision).
  - Push order between models and duplicates from a lost response: they need a change in the client or in the `/sync/` protocol (back and front).
  - Production without the deploy by digest.
  - `promote` deadlocks on the single runner.
- [ ] **Financial history per facility, open part**: a scoped user on a single-facility account has no selector to reach their history, no backfill of earlier months, rows of a deleted facility. See `open-findings`, "Financial history per facility". Repos: `terracore-back` and `terracore-front`.
- [ ] **Sessions, open part** after closing sessions on password change: tokens issued before the change, password changed from `/lw-console/`, role fixed in the JWT, unencrypted tokens in the browser. See `open-findings`, "Sessions and roles". Repos: `terracore-back` and `terracore-front`.
- [ ] **Drop the `Vacuna`, `RegistroVacunacion` and `DosisVacunacion` models and tables** (TODO #55). The code is gone (#283); only the models and their migrations remain. Needs the production row count first (see "Owner operations"). `Notification.Type.DOSIS_COMPLETADA` stays as a choice for old rows; nothing emits it.
- [ ] **`health_cost` of the batch** (today 0). `labor_cost` already adds the staff expenses linked to the batch and Enterprise splits `fixed_costs` and `variable_costs`; only `health_cost` is still 0 (checked 2026-12-06 in `backend/finance/services.py`).
- [ ] **Labor in the cost and margin per crop** (mechanism to be defined). Today `crop_profitability` only adds `Crop.planting_cost`, `Crop.maintenance_cost` and the supplies of the linked batches. `Crop` has no labor field, `LoteCost.labor_cost` does not enter the per-crop calculation and `ProductionBatch.hours_worked` is informational only, so the margin per crop is overestimated (checked 2026-12-06, `f4e85bc`). No committed date.
- [ ] **Cattle reproductive control**: track the age of heifers to know when they are ready for service with the bull, plus the associated reproductive control. `Animal` already has `sex`, `mother`, `species`, `purposes` and `age` (computed text), but no reproductive status, service, gestation or calving, and no notification uses `birth_date` as a trigger (checked 2026-12-06, `f4e85bc`). Repos: `terracore-back` and `terracore-front`. No committed date.

## AI assistant (pending)

App assistant per plan, from the TerraCore AI assistants proposal. Not implemented; do not announce publicly as available. The landing chatbot lives in `terracore-page`, the guide assistant in `terracore-docs` and the chat UI in `terracore-front`.

**Models and providers (shared)**

- LLM: Anthropic API, Claude Sonnet 5.5 (`claude-sonnet-5-5`) for the app assistant; Claude Haiku 5.5 (`claude-haiku-5-5`) for the landing and the public guide.
- Embeddings: Voyage AI. Check its documentation for the current multilingual model when implementing.
- Keys only on the server (backend environment variables), never in the client or the repository.

**Availability per plan** (gating in the backend with `Tenant.plan`)

- Semilla: no assistant. The backend answers 403 and the front does not show the chat.
- Profesional: data assistant plus full-text search in the guide.
- Enterprise: data assistant plus semantic search in the guide (later phase).

**New Django app `assistant/`**

- Tool calling with Anthropic's official Python SDK (Claude Sonnet):
  - Tools call existing functions of `services.py` (finance, production, inventory, animals, health, crops, dashboard) as the authenticated user.
  - They respect `request.tenant`, `scope_to_permitted_facilities`, `operation_type` and the plan's Finance level.
  - Free-form SQL or queries outside the services are forbidden. At most 5 tool calls per message.
- Guide search:
  - One table of fragments in the backend's PostgreSQL, fed by a Celery task triggered by the `repository_dispatch` of `terracore-docs`: it downloads the published JSON, updates fragments by hash and deletes removed ones.
  - Profesional: PostgreSQL full-text search (`spanish` configuration, `tsvector` plus a GIN index).
  - Enterprise (later): a pgvector column in the same table, with Voyage AI embeddings computed by the same task only for changed fragments. Not a separate index.
- PDF reports: WeasyPrint with Django templates, generated in Celery, downloadable when done. Start with the Finance module. Numbers come from the services; the model only picks the period and filters, and may write a summary.
- History: `Conversation` and `Message` models with an FK to `Tenant`, UUID PK and tenant filtering.
- Consent per tenant:
  - Only a user with `role=admin` accepts or revokes. Stored on `Tenant`: the user who accepted, date and time, and terms version.
  - While there is no valid consent for the current terms version, every assistant endpoint answers 403.
  - The consent belongs to the tenant and stays if the admin who accepted leaves; a new terms version requires accepting again.
- Usage metering: one record per message and per PDF (tenant, user, input and output tokens, model, date) to enforce limits and compute costs.
- Tests: tenant isolation, gating by plan and `operation_type`, blocking without consent, limits reached, prompt injection trying to reach data of another tenant or facility.
- Legal: update the terms and the privacy policy for data processing by an AI provider (Anthropic), under Law 1581 of 2012.

**Proposed limits** (adjustable after measuring the real cost)

| Plan | Limits |
|---|---|
| Profesional | 400 messages per month per tenant, 40 per user per day, 20 PDFs per month per tenant, context of the last 10 turns, answer of at most 1,500 tokens, history kept 90 days |
| Enterprise | 2,000 messages per month per tenant (adjustable by contract), 150 per user per day, 100 PDFs per month per tenant, context of the last 20 turns, answer of at most 2,000 tokens, history kept 365 days |

- Tenant counters reset on its billing date. On reaching a limit, answer 429 with a clear message.
- Monthly spend limit set in the Anthropic console, with an alert at 80%.

## Engineering standards adoption (audit 2026-12-07)

Read-only audit of this repository against engineering-standards v1.14.1, taken on 2026-12-08 (UTC), rechecked on 2026-12-09 against `origin/dev`. Each item is a gap to close, normally through the repository's `Adopt engineering-standards` issue. Branch protection details (reviews, admins, push allowlist) could not be read and are not listed.

### Repo settings and metadata

- [ ] **License detected**: GitHub license `NOASSERTION`: LICENSE text is not the `templates/docs/licenses/PROPRIETARY` text (holder "Lúmina W S.A.S", own wording). Recopy the template.

### 1. Agent and git flow text

- [ ] **`AGENTS.md` points to `.agents/agent-standard.md`**: No `AGENTS.md`; only lowercase `agents.md` (Spanish) with no reference to `.agents/agent-standard.md`. Create `AGENTS.md` from `templates/agents/AGENTS.md`.
- [ ] **`CLAUDE.md` imports `@AGENTS.md` and `@.claude/shared-git-flow.md`**: `CLAUDE.md` imports only `@.claude/shared-git-flow.md`; no `@AGENTS.md`, no `@.agents/agent-standard.md`; not the template shape (Critical / Claude Code / Shared git flow).
- [ ] **Language English**: `CLAUDE.md`, `agents.md` and workflow comments (`codeql.yml`, `security.yml`, `deploy-on-dispatch.yml`) are in Spanish (agent standard "Language and writing").

### 2. Enforcement layers

- [ ] **Layer 1 hooks installed by `setup.sh`**: `package.json` has `@lumina-w/dev-standards: github:lumina-w/dev-standards#v0.6.0` but no `prepare`/`postinstall`; no `.devcontainer/install-standards.sh`. Nothing installs the hooks.
- [ ] **Local `pre-push` hook runs on the host**: the owner's clone has a hand-written `.git/hooks/pre-push` that activates a host `.venv`, runs `pip install --dry-run`, `ruff` and `black` on the workstation and reaches `pypi.org`, against the container standard (checks run in the `dev` image: `docker compose run --rm -w /workspace web ruff check .`). On 2026-12-09 it blocked a docs-only push in an agent session. Replace it with the standard hooks installed by the devcontainer, or make it call the `dev` image. Depends on: Claude, on the owner's machine.
- [ ] **Code owner review on dev**: repo-sync log: `code owner review: waiting for a CODEOWNERS that covers /.github/workflows/`. Cause: `.github/CODEOWNERS` is `* @wavival`, not `templates/codeowners/CODEOWNERS`. Copy the template unchanged.

### 4. Pull request flow into dev

- [ ] **commitlint config current**: Resolves `@lumina-w/dev-standards` v0.6.0 (no `release` scope). Bump the package to the current release.
- [ ] **`validate-pr-base` caller**: `validate-pr-base.yml` types lack `auto_merge_enabled`.
- [ ] **CODEOWNERS from template**: See section 2 (`* @wavival`).
- [ ] **Claude Code Review**: `claude-code-review.yml` -> `agents/shared-claude-code-review.yml@v5`; fails (not skips) on `lumina-w-automerge[bot]` PRs (run `47942023656`), blocking promotion. Fix lives in `lumina-w/agents` (allowed bots / skip list).

### 5. Promotion and release

- [ ] **Promotion actually merging**: Runs `47944471038` (2026-12-07) and `47684914612` (2026-12-06) failed; PR #327 still open; non-green: `review / Claude Code Review` fail. stg unchanged since 2026-12-05.
- [ ] **stg/main workflows current**: stg and main `ci.yml`/`validate-pr-base.yml` call `lumina-w/agents/...@v4`; `.github/dependabot.yml` still on stg and main. Resolves once promotion runs.
- [ ] **`release.yml` -> `shared-release-flow.yml`**: Missing (v1.12.0 adoption). No tags `vX.Y.Z`/rc.
- [ ] **`images` job -> `shared-release-image-tags.yml`**: Missing (v1.13.0 adoption); repo publishes `ghcr.io/lumina-w/terracore-back`.

### 6. Delivery

- [ ] **CD builds `runtime`, Trivy, push by digest**: `cd-staging.yml`/`cd-production.yml` are local copies (build `target: runtime`, digest check) instead of calling `shared-cd-docker-publish.yml`; Trivy `severity: CRITICAL` only, the standard fails on fixable CRITICAL **and HIGH**. No `.trivyignore`.
- [ ] **`DEPLOY_ENABLED_STG` / `_PROD` gating**: Deploy jobs have no condition on these variables (checklist section 6); variables themselves not readable (403).

### 7. Container dependencies

- [ ] **`HEALTHCHECK` in image**: None in `backend/Dockerfile` (only compose healthchecks).
- [ ] **One lockfile `uv.lock`, no `requirements*.txt`**: `backend/requirements/{base,dev}.{in,txt}` + `pip install --require-hashes`; no `pyproject` deps/`uv.lock`.
- [ ] **Language version from `.python-version`**: No `.python-version`; `3.14` hard-coded in Dockerfile `FROM` and workflows.
- [ ] **`.devcontainer/devcontainer.json`**: Missing.

### 8. AI agents

- [ ] **Adopt issue sections resolved**: #380: 7 sections pending, none ticked; stale agent PR #374 (v1.9.0 recopy) is still open.

### 10. Environment and API reference

- [ ] **Ports / hostnames**: `backend/docker-compose.yml` publishes `8000:8000` and DB `5433:5432`; `rules/environments.json` gives api 8003, db 55430, `api.terracore.localhost`.
- [ ] **Committed `openapi.yaml` + oasdiff**: No `openapi.yaml` in tree (drf-spectacular serves `/api/v1/schema/`). Planned check, but the committed file is a standard rule.

### Documentation standard

- [ ] **README.md template / title / description**: Opens `# TerraCore • API`; docs_check: must open with `# TerraCore Backend` and repeat the description.
- [ ] **AGENTS.md**: Missing (see section 1).
- [ ] **SECURITY.md**: Missing.
- [ ] **LICENSE**: See repo settings (not template).
- [ ] **CHANGELOG.md**: Missing.
- [ ] **`docs/architecture.md`, `docs/runbooks/`**: Both missing (docs_check "required for a backend repository").
- [ ] **Table of contents**: `docs_toc.py` reports files without a table of contents (CLAUDE.md, README.md, agents.md, docs/API.md, docs/DEPLOYMENT.md, docs/PRODUCTION_READINESS.md).
- [ ] **Stray files**: `tmp/pr-check.txt` committed on dev.

### Security testing

- [ ] **DAST baseline after stg deploy + full weekly vs stg, signed in**: No `shared-dast-zap.yml` caller, no `.zap/`, no test account wiring.
