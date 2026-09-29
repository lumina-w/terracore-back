# CLAUDE.md — TerraCore Runtime Context

## Deploy

✅ Backend en producción: **https://terracoreapp.co** (Hostinger VPS, IP `77.37.49.224`)

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.14, Django 6.0, Django REST Framework 3.18 |
| Base de datos | PostgreSQL 16 (Docker, sin puerto expuesto en prod) |
| Auth | JWT stateless (access + refresh token) — `djangorestframework-simplejwt` |
| Email | SMTP Gmail |
| OAuth | Google OAuth (access_token → tokeninfo: valida `aud` y `email_verified`) |
| Proxy | Nginx (SSL, rate limiting, restricción de red del admin) |
| Tareas asíncronas | Celery 5.6 con Redis 7 (broker y result backend) |
| Scheduler | Celery Beat (`django_celery_beat`, tareas de billing) + `django-apscheduler` (`manage.py runscheduler`) |
| Containers | Docker, Docker Compose |
| CI/CD | GitHub Actions (pytest + pip-audit + deploy SSH a Hostinger) |

## Multitenancy

Cada modelo operativo tiene `tenant_id` (FK → Tenant). El `tenant_id`
se extrae del JWT en cada request — nunca del body ni de la URL.
Todo queryset base filtra por `tenant_id` antes de responder.

## Tipo de operación

`Tenant.operation_type` (`ganadera` / `agricola` / `mixta`, default `mixta`) dice
qué produce el cliente y con eso qué módulos le corresponden: una operación
ganadera no ve Cultivos y una agrícola no ve Animales. Se lee en
`GET /api/v1/billing/status/` y solo un admin lo cambia con `PATCH` en esa misma
ruta.

Es una decisión de presentación, no un permiso: el backend no bloquea endpoints
por tipo de operación. Quien decide el acceso sigue siendo el plan y el rol.

## Plan

`Tenant.plan` (`semilla` / `profesional` / `enterprise`, default `semilla`) es la
única fuente del plan contratado. Todo el gating lo lee de ahí: `PlanBasedPermission`
(`core/permissions.py`), `tenant_plan_level()` (`finance/services.py`) y los topes de
usuarios, sedes y el rol Colaborador. `User` no guarda plan, y `/auth/users/me/` no lo
expone: el cliente lo lee en `GET /api/v1/billing/status/`.

No existe un plan `trial`. Un tenant en prueba se gatea por el plan que está probando;
que esté en prueba lo dicen `Tenant.trial_ends_at`/`billing_status`.
`FinancialStatement.PlanLevel` es otro concepto: la foto del nivel de detalle con que se
generó cada P&L.

## Estructura de Apps

```
backend/
  core/          # Tenant model, TenantMiddleware, TenantManager, permissions, audit, validators
  accounts/      # User, PasswordResetToken, EmailConfirmationToken; auth + user management
  animals/       # Animal
  crops/         # Crop; mismo patrón que animals/ (código único por tenant, borrado suave, import CSV)
  inventory/     # Supply, Tool
  production/    # ProductionBatch (filtro ?category_group=ganaderia|cultivos; FK opcional a Crop)
  health/        # VaccineRecord (+ Vacuna/RegistroVacunacion/DosisVacunacion: deprecados, sin ruta en el router, modelos y tablas intactos)
  dashboard/     # métricas agregadas (solo lectura, sin modelos propios)
  finance/       # FinancialStatement, LoteCost, LossRecord, Supplier, Purchase, PurchaseItem; CRUD por plan
  facilities/    # Facility, UserFacilityPermission (autoriza: recorta todo listado con sede); tope por plan
  billing/       # Tenant (billing_status, cancelación programada 30 días), PaymentMethod, Payment; webhook Wompi
  notifications/ # Notification; señales post_save/post_delete en todos los modelos operativos
  exports/       # flujo request/approve/reject/consume de exportación CSV, gated por plan
  sync/          # sincronización offline
  console/       # panel interno de solo lectura (ops)
```

## Estructura del Repositorio

```
terracore-back/
  backend/           # proyecto Django — ver "Estructura de Apps" abajo
  docs/               # API.md (contrato de respuesta y endpoints), DEPLOYMENT.md (VPS Hostinger)
  ops/                # backup-pg.sh, backup-media.sh, backup-all.sh, restore-pg.sh, install-cron.sh
  deploy.sh           # production deploy script, run over SSH by the `deploy` job of .github/workflows/cd-production.yml (deploy-stg.sh is the staging one, run by cd-staging.yml)
  .github/workflows/  # ci.yml (PRs only: lint+test+docker build+gitleaks, no deploy), cd-staging.yml / cd-production.yml (push to stg / main: pytest gate, then SSH deploy), deploy-on-dispatch.yml (repository_dispatch from terracore-front, plus workflow_dispatch to re-apply a digest by hand), security.yml (pip-audit + bandit), codeql.yml, validate-pr-base.yml, claude.yml (runs Claude on an issue labeled `dev-ft-ready`), commit-lint.yml (commitlint on every push, rules in `.commitlintrc.json`), pr-title.yml (PR title against the same `.commitlintrc.json`), promote-dev-to-stg.yml (daily `dev -> stg` promotion PR, merged once the required checks pass; needs a `PROMOTE_TOKEN` repo secret), delete-merged-branches.yml (every 12h, deletes branches of PRs merged into `dev`), automerge-dev.yml (arms squash auto-merge on every non-draft PR into `dev` except Dependabot's, authenticated with `PROMOTE_TOKEN`; required checks still gate the merge)
```

## Deploy — Environments, llaves SSH y el runner self-hosted

Los tres workflows que entran al VPS (`cd-staging.yml`, `cd-production.yml`,
`deploy-on-dispatch.yml`) atan su job de deploy a un GitHub Environment, así que sus
secrets/vars y sus reglas de protección aplican al job y cada deploy queda registrado en el
Environment correspondiente.

| Workflow | Job con `environment:` | Environment | Llave SSH | Runner |
|---|---|---|---|---|
| `cd-staging.yml` | `deploy` | `staging` | `HOSTINGER_SSH_KEY_STG` | `ubuntu-latest` (hosted) |
| `cd-production.yml` | `deploy` | `production` | `HOSTINGER_SSH_KEY` | `ubuntu-latest` (hosted) |
| `deploy-on-dispatch.yml` | `deploy` | `${{ needs.validate.outputs.environment }}` | ninguna | `[self-hosted, terracore-vps]` |

`deploy-on-dispatch.yml` corre en un runner self-hosted registrado en el propio VPS
(usuario de sistema `gh-runner`, en el grupo `docker`) en vez de en un runner hosted de
GitHub por SSH: el datacenter de Hostinger descarta el tráfico SSH entrante desde rangos de
IP de proveedores cloud (Azure, donde corren los runners hosted), sin ninguna regla visible
ni en el firewall del propio VPS ni en el panel de Hostinger — así que un runner hosted nunca
lograba conectar (`dial tcp ...: i/o timeout`, reproducible al 100%). El runner self-hosted
solo necesita salida hacia github.com, no conexión entrante, así que evita el problema por
completo. `cd-staging.yml`/`cd-production.yml` siguen en `ubuntu-latest` con SSH porque
corren sobre el propio checkout del repo (no reciben un `client_payload` externo) y no se han
migrado.

**`gh-runner` en el grupo `docker` equivale a acceso root sobre el VPS** (Docker no aísla al
usuario que puede hablarle sin sudo). Por eso el runner `terracore-vps` va **solo** en el job
`deploy` de `deploy-on-dispatch.yml`, que únicamente dispara el propio `repository_dispatch`
de terracore-front o un `workflow_dispatch` manual de alguien con acceso de escritura a este
repo. Nunca lo pongas en `ci.yml` ni en ningún job que corra sobre `pull_request`: un PR
externo con ese runner ganaría control del VPS de producción.

Staging y producción siguen usando llaves distintas en los otros dos workflows:
`HOSTINGER_SSH_KEY_STG` para staging y `HOSTINGER_SSH_KEY` para producción. Ambas son
secrets de Actions a nivel de repo.

`deploy-on-dispatch.yml` está partido en dos jobs porque `environment:` no admite
expresiones que dependan de pasos del propio job — el valor tiene que venir de `needs`:

- `validate` — valida `client_payload.environment` (solo `stg` o `main`) y
  `client_payload.image_digest` (`sha256:` + 64 hex en minúscula), y expone
  `outputs.environment` con el nombre del GitHub Environment: `stg` → `staging`,
  `main` → `production`. Los nombres internos que manda el front (`stg`/`main`, sus
  propias ramas) no son los nombres de los Environments de este repo.
- `deploy` — `needs: validate`, `environment: ${{ needs.validate.outputs.environment }}`,
  y hace el `docker compose up` directamente en el VPS (sin SSH). Conserva el mismo
  `concurrency` group que el job `deploy` de `cd-staging.yml`/`cd-production.yml`, para que
  un dispatch del front y un push directo a `stg`/`main` nunca corran a la vez contra la
  misma ruta del VPS.

`cd-staging.yml`/`cd-production.yml` siguen corriendo antes un step **SSH key fingerprint
(diagnóstico)** que imprime solo el fingerprint SHA256 (`ssh-keygen -lf`) de la llave que ese
run va a usar, nunca la llave — útil cuando un deploy por SSH falla por auth. No aplica a
`deploy-on-dispatch.yml`, que ya no usa SSH.

`ci.yml` no despliega ni publica imagen — solo hace un build de comprobación. La imagen de
producción se construye en el VPS con `deploy.sh`, así que no hay Environment ni llave SSH
que declarar ahí.

## CI — runner efímero `[self-hosted, build, lumina-w]`

Los jobs de CI/automatización corren en runners JIT efímeros de la org `lumina-w` sobre el
build VPS (VPS A): un listener (`gha-listener-lumina-w.service`, usuario de sistema
`gha-runner`, Docker rootless) registra un runner de un solo uso por job dentro de un
contenedor `--rm` sin volúmenes, sin el socket de Docker del host y con `cap-drop ALL` +
`no-new-privileges`. Un job a la vez: los jobs de todos los repos de la org hacen fila. No es
el runner `terracore-vps` del VPS de producción (ese solo va en `deploy-on-dispatch.yml`).

Los workflows compartidos de `lumina-w/agents` reciben el runner por su input
`runner-label: '["self-hosted", "build", "lumina-w"]'`.

| Migrado a `[self-hosted, build, lumina-w]` | Sigue en `ubuntu-latest` | Por qué |
|---|---|---|
| `ci.yml` → `gitleaks`; `commit-lint.yml`; `promote-dev-to-stg.yml`; `automerge-dev.yml`, `delete-merged-branches.yml`, `claude.yml` | `ci.yml` → `lint-and-test`; `cd-*.yml` → `test` | Usan `services:` (Postgres) y el runner efímero no tiene daemon Docker |
| `codeql.yml`, `security.yml`, `pr-title.yml`, `validate-pr-base.yml` | `ci.yml` → `docker-build` | Build de imagen: pendiente del diseño con kaniko (build sin daemon Docker) |
| `deploy-on-dispatch.yml` → `validate` | `cd-*.yml` → `deploy` | Llevan las llaves SSH de producción/staging; no se mueven al build VPS sin decisión explícita |

Un job nuevo solo puede ir al runner efímero si no necesita Docker (`services:`,
`container:`, actions que hacen `docker run`, builds de imagen) ni `sudo`/`apt-get`.

## Convención de Branches

Flujo `dev -> stg -> main`. Todo trabajo nuevo parte de `dev`, nunca de `stg` ni `main`.
`.github/workflows/validate-pr-base.yml` enforces the PR direction: base `stg` only accepts
head `dev`, base `main` only accepts head `stg`, and any base other than `dev`/`stg`/`main`
fails. With base `dev` it accepts any head branch name.

La default branch del repo es `dev` (GitHub settings, no está en el repo). No es cosmético:
Dependabot lee `.github/dependabot.yml` de la default branch y abre sus PRs contra ella, así
que con `dev` por defecto sus PRs nacen con base válida. Cambiarla a `main` volvería a abrirlos
contra `main`, donde `validate-pr-base.yml` los rechaza porque el head no es `stg`.

Branch protection (GitHub settings, not in the repo) on `dev`, `stg` and `main`: PR required
(0 approvals), `enforce_admins` on, no force-push, no deletion. Required checks on all three:
`validate-base / PR base must follow dev -> stg -> main`, `ci / Lint & test (pytest)`, `ci / Docker build (backend)`,
`ci / gate`, `gitleaks / Secret scan (gitleaks)`. Since `ci.yml`'s `ci` job calls
`lumina-w/agents`' `shared-ci-django.yml`, its checks report as `ci / <job name>`, not bare
`<job name>`; a required-checks list still carrying the pre-migration bare names never
resolves. `gate` needs every job in that reusable workflow, so it is the one to actually mark
required once `lumina-w/agents`' repo-sync workflow manages this list (see `rules/flow.json` in
`@lumina-w/dev-standards`); the two others are kept required here in the meantime, since that
workflow does not exist yet. "Up to date before merging" is on only for `dev`. `pr-title / PR title (Conventional Commits)` from `pr-title.yml` is meant to join that list once it has run on a PR. CodeQL, bandit and
pip-audit are informational and never required. The `pytest` check comes from the CD workflows
(push only), not from PRs: never mark it as required.

Since nobody can push to `dev`, bring `stg`/`main` back into `dev` through a temporary branch
cut from `dev` with them merged in, opened as a PR against `dev`.

Los PRs de Dependabot corren con el almacén de secrets de Dependabot, no con el de Actions: un
secret que solo exista en Actions les llega vacío. `GITLEAKS_LICENSE` tiene que estar en ambos,
porque `gitleaks / Secret scan (gitleaks)` es required y `enforce_admins` impide saltárselo — sin él ningún
PR de Dependabot se puede mergear.

`dev`, `stg` y `main` tienen historia disjunta entre sí (no son fast-forward unas de otras) —
es un estado conocido y aceptado, no lo "arregles" fusionando o reseteando ramas sin pedir confirmación primero.

<!-- shared-git-flow:start -->

### Shared git flow

This section is identical in the eight Lúmina W repos: `terracore-back`, `terracore-front`, `terracore-page`, `okroot-back`, `okroot-front`, `okroot-page`, `luminaw-page` and `blog-w`. Change it in all eight in the same task, or not at all.

**Branches.** Flow `dev -> stg -> main`. Every task starts from an up-to-date `dev`, never from `stg` or `main`, on a branch named `<type>/<short-kebab-case-description>`. Types: `feature`, `fix`, `chore`, `refactor`, `docs`, `test`, `security`. Dependabot's `dependabot/` branches are exempt. Branch names are a convention: no CI check enforces them.

**Commits and PR titles.** Conventional Commits: `<type>(<scope>): <imperative summary>`, in English, lowercase after the colon, no trailing period, at most 72 characters, no em-dash (U+2014). The scope is mandatory.

- Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`.
- Scopes: `api`, `ui`, `db`, `auth`, `ci`, `deploy`, `docs`, `config`, `tests`, `security`, `deps`, `core`, `seo`, `a11y`.

`.commitlintrc.json` enforces both lists, the mandatory scope and the length. `commit-lint.yml` checks every pushed commit and `pr-title.yml` checks the PR title, which is what lands on the base branch after the squash merge. No tool checks the em-dash rule: apply it by hand. Where a repo has a `.github/dependabot.yml`, its commit prefixes are `chore(deps)` for packages and images and `chore(ci)` for GitHub Actions, so its PRs pass the same checks.

**Pull requests.** Base `dev`, not a draft, one branch and one PR per task. The body is in English with `## What`, `## Why`, `## Test plan` and `## Not verified`; only tick a test-plan item that was actually run, naming the command and its result. Promotion is PR-only and one stage at a time, `dev -> stg` then `stg -> main`, and `validate-pr-base.yml` rejects any other base and head pair. The one exception is a head whose tree is identical to `dev` or `stg` (`git diff --quiet`), the only way to resolve a promotion conflict while both branches are protected. That check reads the base from the event payload, so after retargeting a PR, edit its title or body to fire a fresh `edited` event instead of re-running the old job.

**Claude.** Claude may commit, push and open the PR without asking: this flow is the standing authorization, for the autonomous dev agent (`claude.yml`) and interactive runs alike. Four layers apply, each one only narrowing the one above it:

1. `~/.claude/CLAUDE.md` on the user's machine: cross-repo defaults.
2. Global hooks on the user's machine: what runs or is blocked before a tool call.
3. This repo's `CLAUDE.md`, which wins over layer 1 where they overlap.
4. The `claude_args` of `claude.yml` (its `--allowedTools` list, where it has one), the hard ceiling for the autonomous run its label triggers.

Claude never pushes directly to `dev`, `stg` or `main`, never merges a PR into `dev` by hand and never merges into `stg` or `main`.

**Merging into `dev` is automatic.** `automerge-dev.yml` arms squash auto-merge on every non-draft PR into `dev` from a branch of this repo, with no label and no human step. Branch protection holds the merge until the required checks are green and the branch is up to date; a red check leaves the PR open. Two kinds of PR are left out on purpose. Fork PRs, so an outside branch cannot merge itself. Dependabot PRs (author `dependabot[bot]`), which wait for the user to review and merge them. The job reads the PR author, not `github.actor`, which changes when someone reopens the PR, and it does not exclude every bot, since a PR opened by the `claude.yml` agent can have a bot author. Everything else merges with 0 approvals once CI is green, including a PR nobody read: that is the accepted trade-off.

Auto-merge is armed with the `PROMOTE_TOKEN` secret, not with the workflow's `GITHUB_TOKEN`. A merge armed with `GITHUB_TOKEN` is made by `github-actions[bot]`, and GitHub starts no workflow for what that token does: no `push` workflow ran on `dev` and the head branch was not deleted. With `PROMOTE_TOKEN` the merge is made by the token's owner, like a manual merge. If the secret is missing, the job fails with an explicit error and the PR stays open.

**Promotions.** `dev -> stg`: `promote-dev-to-stg.yml` opens the PR daily at 10:00 UTC (05:00 Colombia) and merges it once the required checks pass. It opens and merges with the same `PROMOTE_TOKEN`, but waits on the checks with the workflow's own `GITHUB_TOKEN` (`checks: read`, `statuses: read`, `actions: read`): a fine-grained token cannot be granted read access to checks, so `gh pr checks` fails with it and the PR stays open. GitHub may start the scheduled run hours late. Outside that scheduled job, only the user merges it. `stg -> main`: always merged by the user, by hand, with no exception; green checks are a precondition, never a trigger.

**Branch cleanup.** "Automatically delete head branches" is on. On top of it, `delete-merged-branches.yml` runs every 12 hours (04:30 and 16:30 UTC) and deletes the branches of PRs merged into `dev`, skipping `dev`, `stg`, `main`, the default branch, protected and fork branches, branches with an open PR and any branch whose tip moved past the merged PR's head. Run it by hand from Actions with `dry_run` to list what it would delete.

**Shared files.** `automerge-dev.yml`, `commit-lint.yml`, `pr-title.yml`, `validate-pr-base.yml`, `delete-merged-branches.yml`, `promote-dev-to-stg.yml` and `.commitlintrc.json` are byte-identical in the eight repos. What differs per repo is `ci.yml`, which runs that stack's gates on every PR (see this repo's done criteria), and the list of required checks in branch protection.

<!-- shared-git-flow:end -->

## Migraciones

- Viven en `backend/<app>/migrations/`, una carpeta por app Django.
- Se generan con `python manage.py makemigrations <app>` y deben llevar nombre descriptivo
  (no dejar el autogenerado `0007_auto_...`).
- CI corre `makemigrations --check --dry-run`: un PR que cambia modelos sin generar la
  migración correspondiente falla el build.
- `deploy.sh` corre `manage.py migrate --no-input` contra producción automáticamente en cada
  deploy a `main` — no hay paso manual aparte.

## Comandos (desde `backend/`, con el venv activo)

| Qué | Comando |
|---|---|
| Tests | `make test` (equivale a `python3 -m pytest --tb=short -q`) |
| Lint | `ruff check .` (desde la raíz del repo, no desde `backend/`) |
| Formato | `black --check .` (desde la raíz del repo) — `black .` para aplicar |
| Django system check | `python manage.py check` (equivale a `make check`) |
| Migraciones pendientes | `python manage.py makemigrations --check --dry-run` |
| Dev server | `make dev` |
| Auditoría de dependencias | `pip-audit --requirement requirements/base.txt --strict` |

No hay typecheck configurado (sin mypy/django-stubs en `requirements/`) — `ruff` + el
Django system check cubren ese rol. No inventes un paso de typecheck que no existe.

## Convenciones de Código

- Snake_case en Python
- Serializers en `serializers.py`, lógica en `services.py` — no en views
- ViewSets con routers DRF — no vistas function-based salvo excepción justificada
- Variables de entorno vía `.env` — ningún secreto en código
- UUIDs como PK en todos los modelos
- Migraciones siempre con nombre descriptivo

## Contrato de Errores — Reglas Críticas

Handler global: `core/exception_handler.py` (registrado en `REST_FRAMEWORK["EXCEPTION_HANDLER"]`).
Documentación completa del contrato: `docs/API.md § Response Format`.

**Clave raíz siempre `detail` (string):**
```python
# ✅
raise ValidationError({"detail": "El insumo no existe en tu inventario."})
return Response({"detail": "Mensaje claro."}, status=400)
# ❌
raise ValidationError({"error": "..."})           # clave "error"
return Response({"errors": {"detail": "..."}})    # anidado
```

**Errores de campo via `raise ValidationError({campo: msg})`** — el handler los convierte a `{"detail": "...", "errors": {campo: [msg]}}` automáticamente.

**Serializers anidados con `many=True`**: desde DRF 3.18 sus errores salen como objeto indexado
por la posición del elemento inválido (`{"items": {"1": {"unit_cost": [...]}}}`), no como array de
strings. Es la única excepción a `campo -> [mensajes]`; está documentada en `docs/API.md § Caso 2b`.
No fijes `LIST_SERIALIZER_ERRORS_AS_DICT = False` para revertirlo: queda deprecado y DRF lo elimina en 3.20.

**Contexto adicional al mismo nivel que `detail`** (no anidado):
```python
return Response({"detail": "Stock insuficiente.", "available": 5.0, "requested": 10.0}, status=400)
```

**Mensajes: español, segunda persona singular (tú):**
- ✅ "tienes", "debes", "inicia", "revisa"
- ❌ "tenés", "debés", "iniciá", "revisá"

**`logger.exception` obligatorio** en todo `except` que no re-lance la excepción.

## Seguridad — Reglas Críticas

1. Ningún endpoint devuelve datos sin validar `tenant_id`
2. JWT requerido en todos los endpoints salvo los de `AllowAny`: `login`, `register`, `confirm-email`, `refresh`, `google`, `forgot-password`, `reset-password`, `waitlist`, `health-check`, y `logout` (se autentica con el propio refresh token, que pone en blacklist).
   `/api/v1/schema/`, `/api/v1/docs/` y `/api/v1/redoc/` no son públicas: exigen
   `is_staff` (`SERVE_PERMISSIONS` en `SPECTACULAR_SETTINGS`), por JWT o por la sesión
   de `/lw-console/`. Un admin de tenant (`role=admin`) no es `is_staff` y recibe 403.
3. Permisos por rol en cada ViewSet — `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly` en `core/permissions.py` ✅
4. Nunca exponer stack traces en respuestas de producción
5. HTTPS obligatorio — no aceptar HTTP en producción
6. FK escribibles hacia modelos con tenant: usar `TenantScopedPrimaryKeyRelatedField`
   (`core/fields.py`), no `PrimaryKeyRelatedField` con `.objects.all()`. Si la FK es
   a `Facility`, usar `PermittedFacilityField` (mismo archivo): además del tenant exige
   una de las sedes permitidas del usuario, o un usuario acotado escribiría en otra sede
7. Endpoint público nuevo: `throttle_scope` obligatorio, y no revelar si un
   email, documento o NIT ya existe más allá de lo imprescindible
8. CORS lo define solo `CORS_ALLOWED_ORIGINS` en Django. Nginx no toca CORS
9. El admin (`/lw-console/`) y el panel (`/console/`) no salen a internet:
   están restringidos por red en nginx y se alcanzan por túnel SSH
10. Las comprobaciones de seguridad fallan cerrado: sin tenant o sin la
    variable de entorno correspondiente se rechaza, no se deja pasar
11. Listado nuevo sobre un modelo con `facility`: pasa por
    `facilities.services.scope_to_permitted_facilities(qs, user)` además del
    filtro de tenant. Sin él, un usuario acotado a una sede ve todas

## Comandos permitidos sin confirmación

Lectura y verificación local: `git status`, `git log`, `git diff`, `git branch -a`,
`make test`, `make check`, `ruff check .`, `black --check .`,
`python manage.py makemigrations --check --dry-run`, `python manage.py check`.

## Nunca Hacer

- Push directo a `dev`, `stg` o `main` — siempre PR (`dev` es la única base válida para ramas
  `feature/`, `fix/`, `chore/`). El merge a `dev` lo hace `automerge-dev.yml` cuando los checks
  requeridos pasan; a `stg` y `main` lo hace la usuaria a mano, nunca Claude
- Tocar `.env`, secretos, `HOSTINGER_SSH_KEY`, `HOSTINGER_SSH_KEY_STG` u otro valor de `secrets.*` de GitHub Actions
- Ejecutar `deploy.sh` o disparar el job `deploy` de `ci.yml` fuera de push a `main`
- Correr `restore-pg.sh` u otro comando destructivo de `ops/` contra una base que no sea local
- Modificar modelos sin migración
- Eliminar campos existentes sin instrucción explícita
- Cambiar la estrategia de multitenancy
- Instalar dependencias sin agregarlas a `backend/requirements/base.txt` (único manifiesto;
  `local.txt` solo hace `-r base.txt`)
- Escribir lógica de negocio en views ni en serializers
- Crear endpoints que omitan el filtro de `tenant_id`

## Criterios de Tarea Terminada

- `ruff check .` y `black --check .` sin hallazgos, corridos desde la raíz del repo
- `make test` (pytest) en verde
- `python manage.py makemigrations --check --dry-run` sin cambios pendientes si se tocaron modelos
- `python manage.py check` sin errores
- Si el cambio toca dependencias, migraciones, modelos, endpoints, rutas, variables de entorno,
  comandos o CI: este `CLAUDE.md` y `docs/API.md`/`docs/DEPLOYMENT.md` reflejan el cambio
