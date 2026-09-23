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
  .github/workflows/  # ci.yml (PRs only: lint+test+docker build+gitleaks, no deploy), cd-staging.yml / cd-production.yml (push to stg / main: pytest gate, then SSH deploy), deploy-on-dispatch.yml (repository_dispatch from terracore-front, plus workflow_dispatch to re-apply a digest by hand), security.yml (pip-audit + bandit), codeql.yml, validate-pr-base.yml, claude-code-review.yml, docs-sync.yml (sincroniza ADR y contenido a Drive cada 12h), claude.yml (runs Claude on an issue labeled `dev-ft-ready`), commit-lint.yml (commitlint on every push, rules in `.commitlintrc.json`), promote-dev-to-stg.yml (daily `dev -> stg` promotion PR, merged once the required checks pass; needs a `PROMOTE_TOKEN` repo secret), delete-merged-branches.yml (every 12h, deletes branches of PRs merged into `dev`), automerge-dev.yml (arms squash auto-merge on every non-draft PR into `dev` except Dependabot's, authenticated with `PROMOTE_TOKEN`; required checks still gate the merge)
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
`PR base must follow dev -> stg -> main`, `Lint & test (pytest)`, `Docker build (backend)`,
`Secret scan (gitleaks)`. "Up to date before merging" is on only for `dev`. CodeQL, bandit and
pip-audit are informational and never required. The `pytest` check comes from the CD workflows
(push only), not from PRs: never mark it as required.

Since nobody can push to `dev`, bring `stg`/`main` back into `dev` through a temporary branch
cut from `dev` with them merged in, opened as a PR against `dev`.

Los PRs de Dependabot corren con el almacén de secrets de Dependabot, no con el de Actions: un
secret que solo exista en Actions les llega vacío. `GITLEAKS_LICENSE` tiene que estar en ambos,
porque `Secret scan (gitleaks)` es required y `enforce_admins` impide saltárselo — sin él ningún
PR de Dependabot se puede mergear. `claude-code-review.yml` se salta los PRs de bots
(`github.event.pull_request.user.type != 'Bot'`): la action los rechaza y ese check no es required.

Name format: `<type>/<short-kebab-case-description>`. Allowed types: `feature`, `fix`, `chore`,
`refactor`, `docs`, `test`, `security`. The history also has `build/` and `ci/`, which are not
allowed types. Automatic `dependabot/` branches are exempt.

`dev`, `stg` y `main` tienen historia disjunta entre sí (no son fast-forward unas de otras) —
es un estado conocido y aceptado, no lo "arregles" fusionando o reseteando ramas sin pedir confirmación primero.

### Claude workflow

Claude may commit, push and open pull requests in this repo, but only through this flow,
with one branch and one PR per task:

1. `git fetch`, then create the task branch from an up-to-date `dev` (never from `stg` or
   `main`), named as described above.
2. Commit on that branch following the commit convention below, run the done criteria first,
   and push only that branch.
3. Open the PR with base `dev`, not as a draft. Merging into `dev` is squash only.
4. Promotion is also PR-only, one stage at a time: `dev -> stg`, then `stg -> main`. Never
   open a PR that skips a stage.
5. Never push directly to `dev`, `stg` or `main`. Every change reaches them through a PR.

Claude does not need permission to commit, push or open the PR: this flow is the standing
authorization, and it holds for the autonomous dev agent (`claude.yml`) and for an
interactive run alike. That authorization is layered, and each layer can only narrow the
one above it:

| Layer | Where | What it sets |
|---|---|---|
| 1 | `~/.claude/CLAUDE.md` (the user's machine, not in the repo) | cross-repo defaults: language, branching, commit and PR format |
| 2 | global hooks (the user's machine, not in the repo) | what runs or is blocked before a tool call |
| 3 | this `CLAUDE.md` | the rules of this repo, which win over layer 1 where they overlap |
| 4 | `.github/workflows/claude.yml` | the dev agent's own `--allowedTools` allowlist, which is the hard ceiling for a run triggered by the `dev-ft-ready` label |

**The merge into `dev` is automatic, the promotions are not.** `automerge-dev.yml` arms
GitHub auto-merge (squash) on every non-draft PR into `dev` that comes from a branch of this
repo and is not Dependabot's, with no label and no human step. Branch protection still holds it: the PR merges only
once `PR base must follow dev -> stg -> main`, `Lint & test (pytest)`, `Docker build (backend)`
and `Secret scan (gitleaks)` are green and the branch is up to date. A red check leaves the PR
open. Claude never merges a PR into `dev` by hand; it opens the PR and lets the checks decide.

`dev -> stg` and `stg -> main` are the opposite, with no exception: green checks authorize
nothing there. Only the user merges a promotion PR, and green checks on it are a precondition,
never a trigger. Claude never merges into `stg` or `main`, and never asks GitHub to. The
daily `dev -> stg` PR that `promote-dev-to-stg.yml` opens and merges is that workflow's own
scheduled job, not something Claude may stand in for.

Two kinds of PR are left out of auto-merge on purpose:

- **Fork PRs**: an outside branch would otherwise merge itself into `dev`.
- **Dependabot PRs** (author `dependabot[bot]`): a dependency bump is the one change nobody
  on the team wrote, so it stays open until the user reviews and merges it by hand. The job
  checks the PR author (`github.event.pull_request.user.login`), not `github.actor`: the
  actor is whoever fired the event, so a person reopening a Dependabot PR would otherwise
  arm it. It does not exclude every bot either (`user.type == 'Bot'`), because a PR the
  `claude.yml` agent opens can carry a bot author and must still merge on its own.

Everything else merges with 0 approvals once CI is green, including a PR nobody read. That
is the accepted trade-off of this setup, not an oversight.

`automerge-dev.yml` and `delete-merged-branches.yml` are byte-identical in `terracore-back`
and `terracore-front`. A change to either one goes to both repos in the same task.

`automerge-dev.yml` arms auto-merge with the `PROMOTE_TOKEN` secret, not with the workflow's
`GITHUB_TOKEN`. A merge armed with `GITHUB_TOKEN` is made by `github-actions[bot]`, and GitHub
starts no workflow for what that token does: while it used that token (#162 to #165), no merge
into `dev` ran `codeql.yml`, `security.yml` or `commit-lint.yml` on push, and "Automatically
delete head branches" left the head branch behind. With `PROMOTE_TOKEN` the merge is made by
the token's owner, the same as a manual merge like #161, which ran those workflows and whose
branch was deleted on merge. If the secret is missing the job fails with an explicit error and
the PR stays open.

## Convención de Commits

Conventional Commits: `<type>(<scope>): <imperative summary>`, always in English, lowercase
after the colon, no trailing period, under ~72 characters, no em-dash (U+2014). The scope is
mandatory.

- Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`,
  `revert`.
- Scopes: `api`, `ui`, `db`, `auth`, `ci`, `deploy`, `docs`, `config`, `tests`, `security`,
  `deps`, `core`.

`.commitlintrc.json` only extends `@commitlint/config-conventional`, so commitlint does not
enforce the mandatory scope or the closed lists: Claude applies them by hand.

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
2. JWT requerido en todos los endpoints salvo los de `AllowAny`: `login`, `register`, `confirm-email`, `refresh`, `google`, `forgot-password`, `reset-password`, `waitlist`, `health-check`
3. Permisos por rol en cada ViewSet — `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly` en `core/permissions.py` ✅
4. Nunca exponer stack traces en respuestas de producción
5. HTTPS obligatorio — no aceptar HTTP en producción
6. FK escribibles hacia modelos con tenant: usar `TenantScopedPrimaryKeyRelatedField`
   (`core/fields.py`), no `PrimaryKeyRelatedField` con `.objects.all()`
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
