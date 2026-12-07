# Deployment Guide — Hostinger VPS

Last updated: 2026-11-17

TerraCore backend deploys to a Hostinger KVM VPS via Docker Compose,
PostgreSQL, Nginx, and Let's Encrypt SSL.

## Infrastructure

| Component | Details |
|-----------|---------|
| VPS | Hostinger KVM, IP `77.37.49.224` |
| OS | Ubuntu 24 LTS |
| Domain | `terracoreapp.co` / `app.terracoreapp.co` |
| Docker Compose | `backend/docker-compose.prod.yml` |
| Services | `db` (PostgreSQL 16), `web` (Gunicorn), `nginx` (reverse proxy + SSL), `scheduler` (`manage.py runscheduler`), `redis`, `celery` (worker), `celery-beat`, `front` (static SPA server) |
| Backend image | `ghcr.io/lumina-w/terracore-back@${BACK_IMAGE_TAG}`: built, scanned and pushed by CD, pulled by `deploy.sh`, never built on the VPS. `web`, `scheduler`, `celery` and `celery-beat` run it |
| Frontend | `ghcr.io/lumina-w/terracore-front:${FRONT_IMAGE_TAG}`, pulled by `deploy.sh`. Nginx proxies `/` to it over the compose network |

### Isolation from other projects

The VPS is shared with other projects of the organization. TerraCore shares
nothing with them but the machine, and nothing it creates has a generic name:

- **Directories:** `/opt/terracore/production` (branch `main`),
  `/opt/terracore/staging` (branch `stg`), `/opt/terracore/certs/staging`
  (staging TLS files) and `/opt/terracore/acme` (certbot webroot for the
  production certificate).
- **Compose projects:** `terracore-prod` and `terracore-stg`, pinned with `name:`
  in each compose file and never derived from the directory name.
- **Containers:** `terracore-*` (production) and `terracore-stg-*` (staging).
- **Networks:** `terracore_prod_net` and `terracore_stg_net`.
- **Volumes:** `terracore_prod_postgres_data`, `terracore_prod_media_data`,
  `terracore_stg_postgres_data` and `terracore_stg_media_data`, plus
  `terracore_prod_private_media` / `terracore_stg_private_media` mounted only in `web` at
  `/app/private_media` (`PRIVATE_MEDIA_ROOT`): identity documents waiting for manual review.
  nginx never mounts it, nothing serves it, and its files are deleted when the request is
  reviewed, so it is deliberately left out of `backup-media.sh`.
- **Env files:** `backend/.env` and `backend/.env.stg`, one per stack. No
  variable, file or secret is shared between stacks or with another project.
- **Backups:** `/opt/backups/terracore/{postgres,media}/{daily,weekly}/`, log in
  `/var/log/terracore-backup.log`, one cron entry owned by `deploy`. The offsite
  copy (`rclone`) syncs `/opt/backups/terracore` only.
- **Ports 80 and 443:** one process per host can listen on them. Production's
  `nginx` service publishes them and serves `backend/nginx/nginx.prod.conf` from
  this repo and nothing else. Another project on the same host needs its own host,
  or a proxy in front of both that belongs to neither project.

Name every new container, network, volume, directory and cron entry with the
`terracore` prefix, and never add a bind mount to a path another project owns.

### Staging behind Cloudflare

`stg.terracoreapp.co` and `app.terracoreapp.co` both resolve to Cloudflare, and both
reach the VPS on 443, which belongs to the production nginx. Without more, the staging
hostname lands on the production nginx and serves the production UI. The staging nginx
therefore publishes `2053:443` on every interface, and a Cloudflare Origin Rule sends
`stg.terracoreapp.co` to origin port 2053 (one of the HTTPS ports Cloudflare proxies).
Staging has been reachable at `https://stg.terracoreapp.co` since 2026-09-30.

One-time setup, done by a person, in this order:

1. Provider firewall. If the VPS provider firewall is active, allow `2053/tcp`, ideally
   only from Cloudflare's published IP ranges. Docker publishes the port through its
   own iptables rules, which `ufw` does not filter, so a `ufw` rule alone neither opens
   nor closes it. On 2026-09-30 no firewall change was needed: the port answered
   through Cloudflare as it was. Whether it also answers directly on the VPS IP,
   outside Cloudflare, has not been checked.
2. Recreate `terracore-stg-nginx` with the new port mapping. The first image deploy of
   2026-09-30 did it (the log said `nginx image changed, restarting nginx too`) and
   `docker port terracore-stg-nginx` then showed `443/tcp -> 0.0.0.0:2053`. If a deploy
   ever leaves it as it was, run once:
   `docker compose --env-file backend/.env.stg -f backend/docker-compose.stg.yml up -d --no-deps nginx`.
3. In Cloudflare:
   - The DNS record of `stg` is proxied (orange cloud).
   - SSL/TLS mode of the zone: Full or Full (strict). It is Full, and no Configuration
     Rule was needed.
   - Origin Rule `stg a puerto 2053`: filter `Hostname equals stg.terracoreapp.co`
     (the expression `(http.host eq "stg.terracoreapp.co")`), action Rewrite port to
     2053. Leave the Host header, the SNI and the hostname alone. Build the filter in
     the rule's expression editor: the first attempt pasted the expression as text
     into the `URI Full wildcard` field, which is a different filter, and had to be
     redone.

Check: `https://stg.terracoreapp.co/api/v1/health/` answers 200, and the JavaScript
bundle served at `https://stg.terracoreapp.co/` is not the one served at
`https://app.terracoreapp.co/` (different `assets/index-*.js`), which proves the
hostname reaches the staging nginx and not the production one. From the VPS the same
health check goes through loopback with the staging Host, as `deploy-stg.sh` does:
`curl -k -H 'Host: stg.terracoreapp.co' https://127.0.0.1:2053/api/v1/health/`.
`/console/` and `/lw-console/` stay closed: `nginx.stg.conf` allows only loopback and
private ranges there, so nothing that arrives from the internet, Cloudflare included,
reaches them.

#### What the nginx configs rely on from Cloudflare

Both `nginx.stg.conf` and `nginx.prod.conf` restore the visitor's address from
`CF-Connecting-IP` for connections that come from Cloudflare's published ranges
(`set_real_ip_from`, https://www.cloudflare.com/ips/); a connection from anywhere
else keeps its own address, so the header cannot be spoofed. Without it every
visitor behind the same Cloudflare node shared one `limit_req` bucket and one DRF
throttle key. The list is copied into the two files: refresh it when Cloudflare
changes it. A request over a `limit_req` zone is answered `429` with a JSON
`detail` body (`@rate_limited`), not nginx's default `503`. The CSP `connect-src`
lists `https://sandbox.wompi.co` and `https://production.wompi.co` because the
front tokenizes the card with a browser `fetch` to Wompi, and
`https://api.open-meteo.com` and `https://geocoding-api.open-meteo.com` because the
Panel's welcome asks Open-Meteo for the weather of the facility from the browser.

#### Testing flows in staging: what must point to staging

Staging shares the VPS, the Cloudflare zone and some accounts with production, so a
flow tested there is only meaningful if nothing in it points at production. Before
trusting a test, check:

- **The front bundle talks to staging.** `VITE_API_URL` comes from the `staging` GitHub
  Environment of `terracore-front` and is baked into the bundle at build time. It must
  be `https://stg.terracoreapp.co/api/v1` (same origin as the front). A value of
  `https://terracoreapp.co/api/v1` makes the staging UI call the production API.
  Verify on the VPS, printing only domains and key prefixes:

  ```bash
  D=/usr/share/nginx/html
  docker exec terracore-stg-front sh -c "grep -rhoE 'https://[A-Za-z0-9.-]*terracoreapp\.co[A-Za-z0-9/._-]*' $D | sort | uniq -c"
  docker exec terracore-stg-front sh -c "grep -rhoE 'pub_(test|prod)_|(sandbox|production)\.wompi\.co' $D | sort | uniq -c"
  ```

- **Hosts and origins.** `config/settings/staging.py` already allows
  `stg.terracoreapp.co` in `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` and
  `CORS_ALLOWED_ORIGINS`. `.env.stg` must set `FRONTEND_URL=https://stg.terracoreapp.co`:
  password recovery and email confirmation build their links from it.
- **Separate secrets.** `SECRET_KEY` and `DB_PASSWORD` of `.env.stg` must differ from
  the production ones. Sharing the Google OAuth client, the Wompi keys or the SMTP
  account with production is a choice to make on purpose, not a default.
- **Google sign-in.** The OAuth client in `VITE_GOOGLE_OAUTH_CLIENT_ID` and
  `GOOGLE_OAUTH_CLIENT_ID` must list `https://stg.terracoreapp.co` as an authorized
  JavaScript origin in Google Cloud Console, or the Google button fails in staging.
- **Wompi sandbox.** The public key must start with `pub_test_` and `WOMPI_BASE_URL`
  must be the sandbox. The sandbox events URL points at
  `https://stg.terracoreapp.co/api/v1/billing/webhook/`. `.env.stg` also needs
  `WOMPI_INTEGRITY_SECRET` with the sandbox value, the one that starts with `test_integrity_`
  (see § Wompi payments).
- **Disposable data.** Staging has no backup and `deploy-stg.sh` treats its data as
  disposable. Nothing there is worth keeping.

Checked read-only on the VPS on 2026-09-30: the staging bundle calls
`https://stg.terracoreapp.co`, carries a `pub_test_` key and `sandbox.wompi.co`;
`.env.stg` has `FRONTEND_URL=https://stg.terracoreapp.co`, the staging settings module,
`DEBUG=False` and the Wompi sandbox; and staging differs from production in
`SECRET_KEY`, `DB_PASSWORD`, the Google OAuth client, the Wompi keys and webhook secret
and the Brevo API key. Both stacks send through Brevo's SMTP relay with the same SMTP
login (different passwords). The staging bundle still carries production's canonical,
Open Graph and `robots.txt` URLs (`https://app.terracoreapp.co/`).

## One-time Setup

### 1. SSH into the VPS

```bash
ssh deploy@77.37.49.224
```

### 2. Clone the repo

`deploy.sh` self-locates: it resolves `$REPO` from its own file location, so
the repo can be cloned anywhere on the VPS.

```bash
sudo install -d -o deploy -g deploy -m 755 /opt/terracore
git clone git@github.com:lumina-w/terracore-back.git /opt/terracore/production
cd /opt/terracore/production/backend
```

On this VPS every TerraCore environment has its own directory under
`/opt/terracore/`, owned by `deploy`: `/opt/terracore/production` (branch
`main`) and `/opt/terracore/staging` (branch `stg`). The path is this VPS's
convention, not a requirement. If `deploy.sh` is ever invoked from outside the repo
directory (for example a cron job with its own working directory), set
`TERRACORE_REPO_PATH` to override the self-located path. The `deploy` job in
`.github/workflows/cd-production.yml` reads the same override from the
`TERRACORE_REPO_PATH` GitHub Actions variable, with no default: if the variable
is unset or empty the job fails explicitly instead of falling back to a guessed
path. The staging equivalent (`deploy-stg.sh`, triggered by
`.github/workflows/cd-staging.yml` on push to `stg`) reads
`TERRACORE_STG_REPO_PATH` the same way, also with no default.

Both variables point at the **repo root**, not at `backend/`. The `.env` /
`.env.stg` files and the compose files live under `backend/`, so anything
reading them (`deploy.sh`, `deploy-stg.sh`,
`.github/workflows/deploy-on-dispatch.yml`) appends `/backend` itself. On this
VPS: `TERRACORE_REPO_PATH=/opt/terracore/production` and
`TERRACORE_STG_REPO_PATH=/opt/terracore/staging`. If a Deployment
Environment (`staging`, `production`) also defines one of them, that value wins
over the repository and organization ones: keep a single definition.

### 3. Configure environment

```bash
cp /opt/terracore/production/backend/.env.example /opt/terracore/production/backend/.env
nano /opt/terracore/production/backend/.env
```

Required production values:

```env
DJANGO_SETTINGS_MODULE=config.settings.production
SECRET_KEY=<generate: python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())">
DEBUG=False
ALLOWED_HOSTS=terracoreapp.co,app.terracoreapp.co,77.37.49.224

DB_NAME=terracore
DB_USER=terracore
DB_PASSWORD=<strong password>
DB_HOST=db
DB_PORT=5432

EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp-relay.brevo.com
EMAIL_PORT=587
EMAIL_HOST_USER=<Brevo SMTP login>
EMAIL_HOST_PASSWORD=<Brevo SMTP key>
DEFAULT_FROM_EMAIL=TerraCore <noreply@terracoreapp.co>
FRONTEND_URL=https://app.terracoreapp.co

BREVO_API_KEY=<from Brevo dashboard>
BREVO_LIST_ID=<numeric list ID>

# Inside compose the broker is the service name, not localhost
CELERY_BROKER_URL=redis://redis:6379/0
CELERY_RESULT_BACKEND=redis://redis:6379/0
# Optional: the shared cache (throttle counters). Left out, it is the broker's Redis
# on database 1; see § Shared cache (throttle counters)
# CACHE_URL=redis://redis:6379/1

WOMPI_PUBLIC_KEY=<pub_prod_...>
WOMPI_PRIVATE_KEY=<prv_prod_...>
WOMPI_EVENTS_SECRET=<events secret from the Wompi webhook config>
# Third secret, not the private key nor the events secret. See § Wompi payments
WOMPI_INTEGRITY_SECRET=<prod_integrity_...>
WOMPI_BASE_URL=https://production.wompi.co/v1

# Optional: WhatsApp alerts. Off by default; see § WhatsApp notifications
WHATSAPP_ENABLED=False
```

`.env.example` documents every `WHATSAPP_*` variable (token, sender number id, API version,
template language and names). Nothing else is needed for `.xlsx` imports: `openpyxl` ships in
`backend/requirements/base.txt`, so it is already in the image.

### 4. SSL Certificate (Let's Encrypt)

The app is served on `app.terracoreapp.co`, and that is the name of the
certificate (`terracoreapp.co` itself is the landing page, hosted elsewhere).
The first issuance can use `--standalone` because nothing listens on port 80
yet. Renewal cannot: once the stack is up, `nginx` holds ports 80 and 443, so
switch the certificate to the webroot method right after the first start
(§ SSL renewal).

```bash
apt install -y certbot
certbot certonly --standalone -d app.terracoreapp.co
# Certificate at /etc/letsencrypt/live/app.terracoreapp.co/
```

Nginx mounts `/etc/letsencrypt` read-only — no further config needed.

### 5. Pull and start

The application image is not built on the VPS. CD Production builds it and prints
its digest in the summary of the job *Build, scan and push image to GHCR*. Log in
to GHCR as `deploy` first (§ GHCR pull credentials), then run the first deploy
with that digest; it pulls every image, records the digest in `backend/.env`,
brings the stack up and runs the migrations:

```bash
cd /opt/terracore/production
bash deploy.sh --first-deploy sha256:<digest from the CD Production summary>
```

### 6. Database migrations

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py migrate --noinput
docker compose -f docker-compose.prod.yml exec web python manage.py collectstatic --noinput
```

Recent migrations that this applies: `crops` `0002_add_hortalizas_crop_type` (Hortalizas crop
type) and `notifications` `0007_notification_preference_whatsapp` (WhatsApp opt-in preferences).
`deploy.sh` and `deploy-stg.sh` already run `migrate` on every deploy.

### 7. Verify

```bash
curl https://terracoreapp.co/api/v1/health/
# {"status": "ok"}
```

## Ongoing Operations

### Deploy updates (automated via GitHub Actions)

Push to `main` runs `.github/workflows/cd-production.yml` in two jobs (tests already
ran on the pull request, inside the `dev` image stage):

1. `image`: builds the `runtime` stage of `backend/Dockerfile` with the BuildKit layer
   cache, scans the image with Trivy (fails on
   a fixable CRITICAL) and pushes `ghcr.io/lumina-w/terracore-back` tagged
   `main-<commit sha>`. The digest goes to the job outputs and to the run summary.
2. `deploy`: runs on the `terracore-vps` runner and calls
   `sudo -n -u deploy /usr/local/sbin/terracore-deploy prod <sha> <digest>`, which
   resets `/opt/terracore/production` to the commit the image was built from
   (`DEPLOY_SHA`, refused if it is not on `origin/main`) and runs `deploy.sh <digest>`
   there (see "Deploy runner" below).

Push to `stg` runs the equivalent `.github/workflows/cd-staging.yml`
(`stg-<commit sha>`), whose `deploy` job runs `terracore-deploy stg`, which runs `deploy-stg.sh <digest>`
in `/opt/terracore/staging`. A red `image` job (for example a fixable CRITICAL
in Trivy) stops the deploy before it reaches the VPS. `deploy-stg.sh` passes
`backend/.env.stg` to every `docker compose` call as `--env-file`, since
`docker-compose.stg.yml` interpolates `DB_*`, `FRONT_IMAGE_TAG_STG` and
`BACK_IMAGE_TAG_STG` from it. The script stops before touching Docker if that file
is missing or `FRONT_IMAGE_TAG_STG` is empty.

### Deploy runner

The `deploy` job of both CD workflows runs on `terracore-vps` (system user
`gh-runner`), which cannot write the checkouts under `/opt/terracore`. The only
thing it runs is the entry point `deploy/runner/terracore-deploy`, as `deploy`,
through a sudoers rule. The entry point validates its arguments, refuses a commit
that is not on the environment's branch and runs the deploy script of that commit.

Setup, as root on the VPS, from an up-to-date checkout:

1. `install -o root -g root -m 0755 deploy/runner/terracore-deploy /usr/local/sbin/terracore-deploy`
2. `visudo -cf deploy/runner/sudoers && install -o root -g root -m 0440 deploy/runner/sudoers /etc/sudoers.d/terracore-deploy`
3. `sudo -u gh-runner sudo -n -l` lists only `/usr/local/sbin/terracore-deploy` as `deploy`.
4. The runner group `terracore-deploy` allows `cd-staging.yml@refs/heads/stg` and
   `cd-production.yml@refs/heads/main`.

Reinstall the entry point after any change to `deploy/runner/`. Tests:
`bash deploy/tests/runner/terracore-deploy.test.sh` (CI job `deploy-runner`).

The image is deployed by digest, like the front: `BACK_IMAGE_TAG` in `backend/.env`
(production) and `BACK_IMAGE_TAG_STG` in `backend/.env.stg` (staging) hold the
`sha256:` digest of the image that is serving traffic. The deploy scripts write it
in place (same inode, owner, mode and ACL), and only after the migration went
through, so an aborted deploy leaves the file naming the image that still runs.
Compose has no default for it: without the variable it refuses to start.

For manual deploy:

```bash
cd /opt/terracore/production
bash deploy.sh                    # redeploys the digest recorded in backend/.env
bash deploy.sh sha256:<digest>    # deploys that image
```

Running `deploy.sh` is preferred over raw compose commands: it pulls the image
before tearing the old stack down (a missing login or digest aborts with the
stack untouched), dumps the database before migrating, records the digest, and
verifies the health endpoint at the end.

On a normal redeploy (an existing `terracore-web` container is present),
`deploy.sh` pulls the image that `web`, `scheduler`, `celery` and `celery-beat`
share, builds `nginx` (the only image still built on the host: it only copies a
config file) and then recreates `web`, `scheduler`, `celery` and
`celery-beat` so they pick up the pulled image and the current `.env`;
`nginx` is recreated only when its image actually changed; otherwise it is
reloaded (`nginx -t && nginx -s reload`). nginx resolves `web` and `front` once,
when it loads its config, so a running nginx would keep sending traffic to the
old address of a recreated container and answer 502. `db`, `redis` and `front`
keep running untouched. The front image deploy
(`.github/workflows/deploy-on-dispatch.yml`) recreates `front` with
`docker compose up -d` and reloads nginx for the same reason. Recreating the Celery containers and the
scheduler on every deploy is deliberate: previously they were left running and
could keep serving a stale image or `.env` until someone recreated them by
hand.

#### Rollback

`deploy.sh` and `deploy-stg.sh` print the digest that is serving traffic
(`serving now:`) before changing anything, and the run summary of each CD run
lists the digest it pushed. To go back, deploy the previous digest:

```bash
cd /opt/terracore/production
bash deploy.sh sha256:<previous digest>       # staging: bash deploy-stg.sh sha256:<...>
```

When a deploy fails its health check, the script prints that exact command.
Migrations only go forward: check that the release being abandoned did not add
one that the previous code cannot run against. The first deploy after the move
to registry images has no digest recorded (the image running then was built on
the host), so that one has no digest to go back to.

> **Trade-off:** recreating `celery`/`celery-beat`/`scheduler` on every deploy
> interrupts any in-flight Celery task. The two charge workers
> (`charge_single_tenant`, `process_expired_trial`) run with `acks_late=True`,
> so on a graceful stop (SIGTERM) the task is redelivered from Redis, and both
> re-check eligibility before charging — a redelivery is a no-op, not a double
> charge. The residual gap is a hard `SIGKILL`/worker-lost mid-task, which the
> default `task_reject_on_worker_lost=False` does not redeliver; for the billing
> tasks that only delays a charge to the next nightly run, since the date
> filters re-select it. A rejected or failed charge leaves `next_billing_date`
> overdue, so extra copies of the task in the queue stay eligible: `process_charge`
> therefore makes one attempt per tenant per local day (a DECLINED or ERROR payment
> created today is returned instead of charging the card again) and the retry is
> the next day's dispatcher run.

### Front image deploys (automated via repository_dispatch)

`.github/workflows/deploy-on-dispatch.yml` listens for a `repository_dispatch`
event of type `front-image-updated` sent by `terracore-front`'s
`docker-publish` job. It writes the received digest into `FRONT_IMAGE_TAG`
(prod, `.env`, path from `TERRACORE_REPO_PATH`) or `FRONT_IMAGE_TAG_STG` (stg,
`.env.stg`, path from the `TERRACORE_STG_REPO_PATH` GitHub Actions variable),
then runs `docker compose -f docker-compose.prod.yml up -d` (prod, `.env` is
compose's own default) or `docker compose --env-file .env.stg -f
docker-compose.stg.yml up -d` (stg, needs the explicit flag since compose
only auto-loads `.env`) — never `docker restart`, since that would not reload
the env file.

Como el workflow corre desde la default branch (`dev`), un arreglo al script
de este workflow surte efecto en el siguiente dispatch sin esperar a `main`.

#### Re-aplicar un digest a mano (`workflow_dispatch`)

Si un dispatch falla, el `.env` del stack queda con el digest anterior. Cuando
GHCR ya no resuelve ese digest, el siguiente `docker compose up -d` muere con
`failed to resolve reference ...: not found` y el stack no levanta — el
despliegue del backend arrastra el fallo aunque el backend esté sano.

El mismo job se puede correr a mano desde Actions -> **Deploy on Front Image
Update** -> *Run workflow*, con dos entradas:

| Input | Valor |
|---|---|
| `environment` | `stg` o `main` |
| `image_digest` | `sha256:` + 64 hex, el digest que publicó `terracore-front` |

El digest vivo sale del job *Build and push image to GHCR* del último `CD
Staging` / `CD Production` verde de `terracore-front`. La validación rechaza
un `environment` desconocido o un digest mal formado antes de tocar el VPS.

#### Runner permissions (`gh-runner`)

The *Deploy updated front image* job runs as the system user `gh-runner`,
directly on the VPS (no SSH, see CLAUDE.md § Deploy). For the stack it deploys
it needs exactly three things:

1. **Reach the stack.** `/opt/terracore` and both checkouts are `755`, so
   `gh-runner` can traverse them and read the compose file. No ACL is needed on
   `backend/` and nothing of TerraCore depends on `/home/deploy`.
2. **Read and rewrite one file:** `backend/.env` (production) or
   `backend/.env.stg` (staging). The job updates the digest line in place
   (`set_env_var` in `deploy-on-dispatch.yml`): the file keeps its inode,
   owner, mode and ACL, so the runner needs write access to that file only, not
   to the directory. `sed -i` would need write access on `backend/` and would
   leave the file owned by `gh-runner`, which is why it is not used.
3. **Talk to Docker and to GHCR.** `gh-runner` is in the `docker` group
   (root-equivalent, see CLAUDE.md § Deploy) and needs its own GHCR login, see
   below.

The env files are owned by `deploy`, mode `640`, with one named ACL entry for
the runner. Production is shown; staging is the same with `.env.stg`:

```bash
f=/opt/terracore/production/backend/.env
sudo chown deploy:deploy "$f"
sudo chmod 640 "$f"
sudo setfacl -m u:gh-runner:rw "$f"     # after chmod, never before
getfacl -p "$f"                         # must show user:gh-runner:rw-
```

`chmod` on a file that has an ACL rewrites the ACL mask from the group bits, so
running it after `setfacl` silently removes the runner's write access. If you
ever `chmod` the file again, run the `setfacl` line again. With the ACL in
place `ls -l` shows `-rw-rw----+`; the `+` is the ACL and the group bits show
the mask, not the `deploy` group's real access (`group::r--`).

`gh-runner` is deliberately **not** added to the `deploy` group (that would give
it write access to the whole checkout) and no ACL is set on `backend/` or on
`/home/deploy`. To remove an ACL entry left from an older setup:

```bash
sudo setfacl -x u:gh-runner /opt/terracore/production/backend   # or .../staging/backend
sudo setfacl -x u:gh-runner /home/deploy
```

**GHCR pull credentials.** The front and backend images are private GHCR
packages and each Docker user has its own credentials: `deploy` (used by
`deploy.sh` and `deploy-stg.sh`, which pull the backend image on every deploy) and
`gh-runner` (used by this job). Without a login the job dies at `docker compose
up -d` (or the deploy script at its pull) with `error from registry:
unauthorized`. Log in once per user, typing the token (read access to packages
only) at the prompt so it never lands in a shell history, a ticket or a chat:

```bash
sudo -u gh-runner -H docker login ghcr.io -u <github-user>
sudo -u gh-runner -H docker manifest inspect \
  ghcr.io/lumina-w/terracore-front@sha256:<a digest that exists>   # JSON, not "unauthorized"

docker login ghcr.io -u <github-user>          # as deploy
docker manifest inspect \
  ghcr.io/lumina-w/terracore-back@sha256:<a digest that exists>    # JSON, not "unauthorized"
```

Use a token that can only read packages (`read:packages`). GHCR has historically
required a classic personal access token for this; check GitHub's current
documentation when creating it, and rotate it when it expires.

### Backups

One cron entry drives everything. Install or repair it with:

```bash
cd /opt/terracore/production
./ops/install-cron.sh --dry-run   # preview the resulting crontab
./ops/install-cron.sh             # apply (idempotent, safe to re-run)
```

That schedules `ops/backup-all.sh` nightly at 02:00, which runs both:

| Script | Contents | Destination |
|---|---|---|
| `ops/backup-pg.sh` | `pg_dump` of the database, gzipped | `/opt/backups/terracore/postgres/{daily,weekly}/` |
| `ops/backup-media.sh` | tar of the `media_data` volume (user uploads) | `/opt/backups/terracore/media/{daily,weekly}/` |

Retention for both: 7 daily, 4 weekly (a Sunday copy). Log at
`/var/log/terracore-backup.log`.

Run it by hand with `./ops/backup-all.sh`.

> ⚠️ **Backups currently live only on this VPS disk.** A disk failure or a lost
> server takes the database and every copy of it at once. Offsite replication is
> implemented but disabled — see § Offsite backups.

### Restore from backup

`restore-pg.sh` expects a **gzipped** dump (it pipes through `gunzip`), so pass
the `.sql.gz` file exactly as `backup-pg.sh` wrote it:

```bash
ls -lt /opt/backups/terracore/postgres/daily/          # pick the one you want
./ops/restore-pg.sh /opt/backups/terracore/postgres/daily/terracore_20260101_020000.sql.gz
```

It asks for confirmation, then **drops and recreates** the database.

Media is a plain tar, restored straight into the volume:

```bash
docker run --rm -v terracore_prod_media_data:/data -v /opt/backups/terracore/media/daily:/backup:ro \
  alpine:3 tar xzf /backup/media_20260101_020000.tar.gz -C /data
```

> **No restore has ever been verified on this server.** A backup that has not
> been restored is not a confirmed backup. Test into a throwaway database:
> ```bash
> LATEST=$(ls -t /opt/backups/terracore/postgres/daily/*.sql.gz | head -1)
> docker exec terracore-db psql -U "$DB_USER" -d postgres -c 'CREATE DATABASE restore_test;'
> gunzip -c "$LATEST" | docker exec -i terracore-db psql -U "$DB_USER" restore_test
> docker exec terracore-db psql -U "$DB_USER" -d restore_test -c 'SELECT count(*) FROM tenants;'
> docker exec terracore-db psql -U "$DB_USER" -d postgres -c 'DROP DATABASE restore_test;'
> ```

### Offsite backups (not active)

`ops/backup-all.sh` can replicate `/opt/backups/terracore` to any rclone-supported
provider. It is off until credentials exist. To turn it on:

```bash
apt install -y rclone
rclone config                     # create a remote, e.g. named "b2"
```

Then in `/opt/terracore/production/backend/.env`:

```env
BACKUP_OFFSITE_ENABLED=true
BACKUP_RCLONE_REMOTE=b2
BACKUP_RCLONE_PATH=terracore-backups
```

Provider credentials stay in `~/.config/rclone/rclone.conf` — never in `.env`,
never in the repo. With `BACKUP_OFFSITE_ENABLED=true` but rclone missing or the
remote unconfigured, the backup run **fails loudly** rather than silently
skipping the copy.

### Monitor logs

```bash
docker compose -f backend/docker-compose.prod.yml logs -f web
docker compose -f backend/docker-compose.prod.yml logs -f db
docker compose -f backend/docker-compose.prod.yml logs -f nginx
docker compose -f backend/docker-compose.prod.yml logs -f celery
docker compose -f backend/docker-compose.prod.yml logs -f celery-beat
docker compose -f backend/docker-compose.prod.yml logs -f scheduler
```

Staging uses its own compose file and env file (same service names, containers
prefixed `terracore-stg-`):

```bash
docker compose --env-file backend/.env.stg -f backend/docker-compose.stg.yml logs -f web
```

**What the backend writes.** `web`, `celery`, `celery-beat` and `scheduler`
run with `config.settings.production` (`staging` on stg), which both take
`LOGGING` from `config/settings/base.py`: one `console` handler on the root
logger, writing to the container's stdout, one line per record:

```
2026-09-29T02:00:04-0500 ERROR billing.services [BILLING_DOUBLE_PAYMENT] tenant=... payment=...
```

- The backend's loggers (apps, Django, Celery) reach that handler at `INFO`
  and above, `billing` and `celery` included. `ERROR` always gets there,
  tracebacks included (`logger.exception` and unhandled 500s).
- `django.request` is set to `ERROR`: only 5xx responses are logged, not every
  4xx. Gunicorn's own access log (`--access-logfile -` in `Dockerfile`)
  already prints one line per request in `web`.
- Celery keeps that handler (`CELERY_WORKER_HIJACK_ROOT_LOGGER = False`), so
  `celery` and `celery-beat` use the same format; `-l info` in the compose
  files sets their level.
- The audit trail (`terracore.audit`, `[AUDIT] ...` lines) keeps its own
  handler on stderr. `docker compose logs` shows stdout and stderr together.

**Filtering.** By level, keeping the service prefix compose adds to each line
(tracebacks are the lines right after an `ERROR`, hence `-A`):

```bash
docker compose -f backend/docker-compose.prod.yml logs web celery celery-beat scheduler \
  | grep -E -A 30 ' (ERROR|CRITICAL) '
```

Narrow it with `--since 24h` (or `--since 2026-09-29T00:00:00`), and add `-t`
for Docker's own receive timestamp. For the double-payment marker, see
§ Troubleshooting.

**Retention.** `web`, `scheduler`, `celery` and `celery-beat` log with the
`json-file` driver and rotation, set once in the `x-app-logging` block of
`docker-compose.prod.yml` and `docker-compose.stg.yml` (`logging: *app-logging`
in each service): `max-size: "10m"`, `max-file: "5"`. Each container keeps at
most 5 files of 10 MB; when the current one fills up Docker starts a new one and
deletes the oldest. `docker compose logs` reads across the rotated files. Why
these values:

- Bounded disk: 50 MB per container, 200 MB per stack, 400 MB with prod and
  stg on the same VPS, next to PostgreSQL, the images and `/opt/backups/terracore`.
- Enough history where it matters: `celery`, `celery-beat` and `scheduler`
  write a few lines per night, so 50 MB is months of billing jobs. `web` is
  dominated by gunicorn's access log (one line per request, around 300 bytes
  once json-file wraps it), so 50 MB is on the order of 150,000 requests.
- `max-file` above 1, so a rotation never drops the whole history at once.

Check what a running container uses with
`docker inspect --format '{{.HostConfig.LogConfig}}' terracore-web`. `db`,
`nginx`, `redis` and `front` have no `logging:` block and still use the Docker
daemon's default (`json-file` without rotation, unless the VPS's
`/etc/docker/daemon.json` sets one); `nginx`'s access log is the one that grows
fastest there.

Rotation bounds the log, it does not keep it: a container's json-file log lives
in that container's directory under `/var/lib/docker/containers/` and is
deleted with it. `deploy.sh` recreates `web`, `scheduler`, `celery` and
`celery-beat` on every deploy (`deploy-stg.sh` does the same on stg), and a
recreated container starts with an empty log, so **the previous container's
logs are gone after a deploy**. Save what you need before deploying, for
example:

```bash
docker compose -f backend/docker-compose.prod.yml logs --no-color web celery \
  > ~/terracore-logs-$(date +%F).txt
```

**Keeping logs across deploys (not implemented, pending a decision).** Options,
none of them in the repo today:

| Option | How | Pros | Cons |
|---|---|---|---|
| `journald` driver | `logging: {driver: journald}` in the compose files instead of `json-file`; read with `journalctl CONTAINER_NAME=terracore-celery --since ...` | One compose change, no new service. Lines go to the host's systemd journal and outlive the container. `docker logs`/`docker compose logs` keep working. Stays on the VPS. | Survives reboots only if the journal is persistent (`Storage=persistent`, or `auto` with `/var/log/journal` present): check on the VPS. Retention (`SystemMaxUse=` in `journald.conf`) is host-wide, outside the repo and shared with system logs. `journalctl` needs root or the `systemd-journal` group. |
| `syslog` driver to host files | `logging: {driver: syslog}` to the host's rsyslog, a rule writing `/var/log/terracore/<service>.log`, and `logrotate` | Plain files on the host, independent of the containers, retention by logrotate. | rsyslog listener, rules and logrotate policy all live on the host, outside the repo. If rsyslog is not listening when a container starts, Docker does not start it; with `mode: non-blocking`, lines are dropped when the buffer fills. `docker logs` only works through Docker's dual-logging cache, which is per container again. |
| External collector | `fluentd`/`gelf`/Loki driver, or an agent shipping to a hosted service | Survives even the VPS. Search and alerts (for example on `BILLING_DOUBLE_PAYMENT`). Retention by plan. | Another service to run or pay for. Logs leave the VPS, and some lines carry personal data (user emails in some `logger.exception` messages), so it needs a data-processing review. Lines can be delayed or dropped when the network fails, depending on the mode. |
| Dump before recreating | `deploy.sh` runs `docker compose logs --no-color --timestamps` for the four services into a host directory before `up -d`, pruned by cron | Keeps `json-file` and this rotation. Smallest change, no new infrastructure. | Only covers recreations done by `deploy.sh`: not `deploy-on-dispatch.yml`'s `up -d` nor a manual one. A snapshot per deploy, not a continuous log. Needs its own pruning. |
| Application log file on a volume | A `WatchedFileHandler` in `LOGGING` writing to a named volume, rotated by the host's `logrotate` | Independent of Docker's log driver. | A second destination to keep in sync with stdout. Python's `RotatingFileHandler` is not safe with several gunicorn workers writing one file, so rotation has to be external. `LOGGING` changes plus a volume per service. |

Suggested: `journald`, if the VPS journal turns out to be persistent. It is one
line per service in the two compose files and keeps history across deploys and
reboots under a host-wide cap. Decide once the VPS audit reports the daemon's
log driver and the journal settings.

### Wompi payments

Card billing follows the Wompi documentation read on 2026-11-12 (docs.wompi.co, Colombia). It was
built from that documentation and tested with mocked HTTP only: nothing here has run against the
Wompi sandbox yet (see the checklist in `docs/PRODUCTION_READINESS.md` § 2).

| Variable | Where the owner finds it | Used for |
|---|---|---|
| `WOMPI_PUBLIC_KEY` (`pub_test_` / `pub_prod_`) | Merchant dashboard, comercios.wompi.co | Not read by the backend: the front tokenizes the card with its own `VITE_WOMPI_PUBLIC_KEY` |
| `WOMPI_PRIVATE_KEY` (`prv_test_` / `prv_prod_`) | Same place | Every backend call: create and void a payment source, charge, query a transaction |
| `WOMPI_EVENTS_SECRET` (`test_events_` / `prod_events_`) | Merchant dashboard, "Secretos para integración técnica" | Checksum of the `transaction.updated` webhook |
| `WOMPI_INTEGRITY_SECRET` (`test_integrity_` / `prod_integrity_`) | Merchant dashboard, "Desarrolladores > Secretos para integración técnica" | `signature` of every charge (`POST /transactions`) |
| `WOMPI_BASE_URL` | `https://sandbox.wompi.co/v1` or `https://production.wompi.co/v1` | API host; it must match the environment of the keys |

The menu names are the ones the Wompi documentation gives (its events page places the same
"Secretos para integración técnica" section under "Mi cuenta"); the prefix of each value tells
them apart.

Each environment has its own four values: a sandbox key against the production URL (or the
other way around) is answered `401`.

**`WOMPI_INTEGRITY_SECRET` is new and has no default.** After adding it to `.env` / `.env.stg`,
recreate `web`, the Celery worker and beat (`docker compose up -d`). Billing fails closed
without it, and without the private key:

- No charge is sent to Wompi. The tenant is not marked `past_due` and no failed payment is
  recorded: the nightly tasks answer `wompi_integration_error`, log at `CRITICAL` with the marker
  `BILLING_WOMPI_MISCONFIGURED` and the next daily run tries again. The same happens when Wompi
  answers `401` (wrong key) or `422 INPUT_VALIDATION_ERROR` to a charge (for example a signature
  made with the wrong integrity secret). Search the worker logs for that marker after the first
  night.
- `POST /billing/payment-method/` answers `503` (no private key) and no card is saved.

**Events URL.** In the Wompi dashboard, the events URL of each environment points at
`https://<host>/api/v1/billing/webhook/`. An event is accepted only within 300 seconds of its own
`timestamp` (anti-replay window), so Wompi's retries of an event that was not answered `200`
(30 minutes, 3 hours and 24 hours later, with the same timestamp) are all rejected with `400`.
What the webhook does not deliver is picked up by polling.

**Polling.** Beat runs `billing.tasks.poll_pending_payments` every 10 minutes (queue `celery`).
It asks Wompi (`GET /transactions/{id}`) for each payment still `pending` that has a transaction
id and applies the answer the same way the webhook does; both are idempotent with each other. It
makes no request when nothing is pending. Each message expires after 10 minutes
(`expire_seconds`), so while no worker consumes the `celery` queue the list grows by six
messages an hour that the worker discards unread when it comes back (§ Celery queues).

**Cards saved before payment sources.** A card saved before this change only has a card token,
which Wompi does not allow to be charged again. It is never sent: such a tenant is treated as
having no card (a monthly charge marks it `past_due`, read-only, and an expired trial stays
read-only) and the Suscripción screen asks the admin to enter the card again. Count them before
the deploy and warn those customers:

```sql
SELECT count(*) FROM payment_methods WHERE wompi_payment_source_id IS NULL;
```

### WhatsApp notifications

In-app alerts can also go out by WhatsApp (WhatsApp Business Cloud API of Meta). Sending is
off until the owner completes the Meta side and sets the variables below in `.env` / `.env.stg`
on the VPS; without them (or with `WHATSAPP_ENABLED=False`) nothing is sent and nothing breaks.
Only users who turned WhatsApp on in their notification preferences (explicit opt-in, off by
default) and have a valid `+<dial> <number>` phone receive messages. Sending runs in the
`notifications.tasks.send_whatsapp_notification` Celery task (queue `celery`, retries with
backoff 1, 2, 4, 8 and 15 min (60 s doubling, capped at 900 s) on network errors, 429 and 5xx; 4xx are not retried).

| Variable | Default | Meaning |
|---|---|---|
| `WHATSAPP_ENABLED` | `False` | Master switch |
| `WHATSAPP_ACCESS_TOKEN` | empty | Permanent token of a System User (secret, never logged) |
| `WHATSAPP_PHONE_NUMBER_ID` | empty | Id of the sender number (not the number itself) |
| `WHATSAPP_API_VERSION` | `v21.0` | Graph API version |
| `WHATSAPP_TEMPLATE_LANGUAGE` | `es` | Template language code |
| `WHATSAPP_TEMPLATE_DEFAULT` | `terracore_alerta` | Template name used by every category |
| `WHATSAPP_TEMPLATE_STOCK`, `_VACCINES`, `_ANIMAL_HEALTH`, `_FINANCE`, `_BILLING`, `_VERIFICATION` | the default | Optional per-category template names |
| `WHATSAPP_WEBHOOK_VERIFY_TOKEN` | empty | Shared token that validates Meta's `GET /api/v1/notifications/whatsapp/webhook/` subscription challenge (fails closed when empty) |
| `WHATSAPP_APP_SECRET` | empty | Meta App Secret used to verify the `X-Hub-Signature-256` HMAC-SHA256 header on `POST /api/v1/notifications/whatsapp/webhook/` (fails closed when empty) |

Every template takes two body variables: `{{1}}` the alert title and `{{2}}` the detail.

**Checklist for the owner (cannot be done from the repo):**

1. Meta Business Suite: create or use a verified Business portfolio (business verification).
2. Meta for Developers: create an app with the WhatsApp product and add a phone number for
   TerraCore. Verify it and set its display name.
3. Create a System User with the `whatsapp_business_messaging` and `whatsapp_business_management`
   permissions and generate a permanent access token. Put it only in the VPS env file.
4. Copy the Phone number ID (not the number) into `WHATSAPP_PHONE_NUMBER_ID`.
5. Create and get approved a Utility template in Spanish (`es`) named `terracore_alerta`, body for
   example `TerraCore: {{1}}. {{2}}` (two variables, no line breaks inside them). Add one template
   per category only if you want different wording.
6. In Meta for Developers → WhatsApp → Configuration → Webhook, point the Callback URL to
   `https://<domain>/api/v1/notifications/whatsapp/webhook/`, set the Verify Token to match
   `WHATSAPP_WEBHOOK_VERIFY_TOKEN`, set `WHATSAPP_APP_SECRET` from App Settings → Basic, and
   subscribe to the `messages` webhook field (delivery statuses `sent`, `delivered`, `read`, `failed`).
7. Update `.env.stg` first, set `WHATSAPP_ENABLED=True`, recreate `web` and the Celery worker
   (`docker compose up -d`), enable WhatsApp from a test account and trigger an alert.
8. Repeat in `.env` for production. Review the Habeas Data policy text (WhatsApp as a channel).
9. Add a payment method on the WhatsApp Business account for conversations outside the free tier.

**Web Push (installed PWA).** The same alerts can also go out as browser push notifications
(`notifications/webpush.py`, Celery task `notifications.tasks.send_webpush_notification`, which
deletes subscriptions answered `404`/`410` and retries `429`/`5xx`). Off until the variables
below are set; without them nothing is sent (fails closed). `config.settings.local` enables it
with a fixed development keypair, never use that one on a server.

| Variable | Default | Meaning |
|---|---|---|
| `WEBPUSH_ENABLED` | `False` | Master switch |
| `WEBPUSH_VAPID_PUBLIC_KEY` | empty | VAPID P-256 public key (base64url), handed to the browser in `/notifications/preferences/` |
| `WEBPUSH_VAPID_PRIVATE_KEY` | empty | VAPID private key (base64url, secret) |
| `WEBPUSH_VAPID_SUBJECT` | `mailto:noreply@terracoreapp.co` | Contact sent in the VAPID claim |

Generate a keypair with the command in `backend/.env.example` (`notifications.webpush.generate_vapid_keypair`).
Changing the keypair invalidates every existing browser subscription.

### Shared cache (throttle counters)

`web` keeps the DRF throttle counters (login, register, password recovery, email
confirmation, Google login, logout, referral code, card registration, profile photo and
verification uploads) and the per-email counter of
`resend-confirmation/` in Redis, through Django's built-in
`django.core.cache.backends.redis.RedisCache` (`CACHES` in
`config/settings/base.py`). All the gunicorn workers share one count, and a
deploy that recreates `web` does not reset it. Before, with no `CACHES` setting,
each worker counted in its own memory, so the real limit was the configured one
times the number of workers (`GUNICORN_WORKERS`, 3 by default).

**Nothing to do on the VPS.** No new variable, service or volume: the cache is the
`redis` container each stack already runs for Celery.

| | Production | Staging |
|---|---|---|
| Redis container | `terracore-redis` | `terracore-stg-redis` |
| Database 0 | Celery broker and results | Celery broker and results |
| Database 1 | cache | cache |
| Key prefix | `terracore-prod` | `terracore-stg` |

- **Location.** `CACHE_URL` is optional. Left out, the URL is `CELERY_BROKER_URL`
  with another database number (`config/cache.py`): same host, port and
  credentials, and the first database from 1 up that neither the broker nor
  `CELERY_RESULT_BACKEND` uses. With `redis://redis:6379/0` for both, that is
  `redis://redis:6379/1`. If `CELERY_BROKER_URL` is not a `redis://` or `rediss://`
  URL, `CACHE_URL` is mandatory: `config.settings.production` and
  `config.settings.staging` refuse to load without it (`require_shared_cache`).
- **Stored as JSON, not pickle.** Django's Redis backend pickles values by default,
  and reading a pickle runs whatever it carries. The cache uses
  `config.cache.JSONCacheSerializer` instead, so a write to that Redis (it has no
  password on the internal compose network) cannot run code in `web`.
- **Never the broker's database.** Django's `cache.clear()` runs `FLUSHDB` on the
  cache's database, whatever the key prefix. Pointing `CACHE_URL` at database 0
  would let it wipe the queued Celery tasks.
- **Key prefix.** Each stack has its own Redis container on its own network, so
  production and staging cannot see each other's keys today. The prefix
  (`production.py`, `staging.py`) keeps the counters apart if they ever share one.
- **Local and tests.** `config.settings.test` and `config.settings.ci` always use
  the in-process memory cache. `config.settings.local` does too unless `CACHE_URL`
  is set, so local development needs no Redis to log in.

A key looks like `terracore-prod:1:throttle_auth_login_203.0.113.7` (prefix,
Django's key version, DRF's `throttle_<scope>_<client>`). The client is the user
id on an authenticated request and otherwise the address nginx reports (§ What
the nginx configs rely on from Cloudflare). Every key expires by itself, in an
hour at most. To look at them, or to lift a limit for one address:

```bash
docker exec terracore-redis redis-cli -n 1 --scan --pattern 'terracore-prod:*'
docker exec terracore-redis redis-cli -n 1 DEL 'terracore-prod:1:throttle_auth_login_203.0.113.7'
```

Redis has no volume: recreating the `redis` container empties the counters. A
normal deploy leaves it running.

**When Redis does not answer.** A throttled endpoint cannot count, so it does not
serve the request: it answers `500` with
`{"detail": "Ocurrió un error interno. Por favor intenta de nuevo más tarde."}`
and the view does not run (nobody logs in while the counters are unreachable).
`web` logs `Unhandled exception in API view` with a `redis.exceptions` traceback.
Each attempt gives up after the 2 second connect and read timeouts set in
`CACHES["default"]["OPTIONS"]`, and the endpoints recover by themselves when Redis
is back. Endpoints with no throttle scope (the business API, `auth/refresh/`,
`/api/v1/health/`) never touch the cache and keep working. `web` has no
`depends_on: redis` in the compose files: it connects on the first throttled
request, not at startup.

### Celery queues

The project uses one queue, `celery`. `CELERY_TASK_DEFAULT_QUEUE = "celery"` in
`config/settings/base.py` makes Celery's own default explicit: beat's billing
jobs (`CELERY_BEAT_SCHEDULE`), the per-tenant tasks they fan out
(`charge_single_tenant.delay` and `process_expired_trial.delay` in
`billing/tasks.py`) and Celery's `celery.backend_cleanup` all publish there. No
task sets `queue=` and there are no `CELERY_TASK_ROUTES`.

| Compose file | Worker command |
|---|---|
| `docker-compose.yml` (local) | `celery -A config worker -l info -Q celery` |
| `docker-compose.prod.yml` | `celery -A config worker -l info -Q celery,default` (transition) |
| `docker-compose.stg.yml` | `celery -A config worker -l info -Q celery,default` (transition) |

**What was wrong.** The worker used to run with `-Q default` while nothing set
a default queue, so everything went to Celery's built-in default, `celery`,
and no worker read it: monthly charges, trial expiry and scheduled
cancellations were enqueued every night and never ran (unless a
`django_celery_beat` row had its queue set to `default` by hand, which nobody
has checked yet).

`tests/test_celery_queues.py` guards it without Docker: it routes every
registered task, every `CELERY_BEAT_SCHEDULE` entry (with its `options`) and
every literal `queue=` in a publishing call through Celery's router, reads the
worker's `-Q` from the three compose files, and fails if something goes to a
queue no worker consumes. A new queue has to be added to `-Q` in the three
files in the same change.

**Checking a running stack** (read-only; `db 0` is the broker database in the
`.env` template, use the number at the end of `CELERY_BROKER_URL`):

```bash
# Queues the worker really consumes, as it reports them (not the compose file)
docker exec terracore-celery celery -A config inspect active_queues
# Messages waiting in each queue
docker exec terracore-redis redis-cli -n 0 LLEN celery
docker exec terracore-redis redis-cli -n 0 LLEN default
# Which tasks are waiting in `celery`, counted by name
docker exec terracore-redis redis-cli -n 0 LRANGE celery 0 -1 \
  | grep -oE '"task": ?"[^"]+"' | sort | uniq -c
# Beat rows that carry a queue of their own (DatabaseScheduler reads the
# schedule from the database; NULL means the default queue, `celery`)
docker exec terracore-db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT name, task, queue, exchange, routing_key, enabled, last_run_at FROM django_celery_beat_periodictask ORDER BY name;"'
```

On stg the containers are `terracore-stg-celery`, `terracore-stg-redis` and
`terracore-stg-db`.

**Transition: the first deploy of this change.** The VPS had not been audited
when this changed, so prod and stg assume the worst case: something may still
be routed to `default` (a hand-edited beat row), so the worker consumes both
queues until that is ruled out. Nothing already queued in either one is left
behind.

What the first worker that reads `celery` does: it drains everything beat left
there since the stack came up, one copy of `check_expired_trials`,
`charge_monthly_subscriptions` and `apply_scheduled_cancellations` per night,
oldest first, and then the per-tenant tasks those copies fan out. Those copies
were published before beat restarted with the 12-hour expiry (`expire_seconds`
43200 on every `CELERY_BEAT_SCHEDULE` entry, § Container Architecture), so they
carry no `expires` header and run whatever their age. (The old
`celery.backend_cleanup` copies are the exception: beat has always given that
entry a 12-hour expiry, so the worker discards them.) Every copy reads the
database as it is at that moment, so the billing work of the missed nights runs
now, at deploy time, not at 01:00 to 03:00. Most duplicates are harmless: a
tenant already charged, cancelled or moved out of `trial` by the first copy is
skipped ("no longer eligible, skipping"), and a charge Wompi left `PENDING`
blocks a second one. **One case
is not:** a monthly charge that Wompi declines, or that fails with an error,
keeps `next_billing_date` in the past (`billing.services.mark_charge_failed`),
so each extra copy of `charge_single_tenant` charges that card again. With N
nights queued in `celery` before that restart, a tenant with a declining card
gets up to N charge attempts in a row.

This backlog is a one-off. Once beat runs with the expiry (in prod, the same
`deploy.sh` run recreates `celery-beat` from the new image), every message it
publishes expires 12 hours later: if the worker is ever down longer than that,
the missed copies are discarded when a worker reads them instead of piling up,
so at most one copy of each daily job is alive at a time and the repeated
charge above cannot build up again. Only the list that is already there when
beat restarts needs the decision below.

Before the first deploy to each environment, with the read-only commands above
and these counts:

```bash
docker exec -i terracore-db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT
  (SELECT count(*) FROM tenants WHERE active AND billing_status IN ('active', 'past_due')
     AND next_billing_date <= CURRENT_DATE AND cancellation_effective_at IS NULL) AS due_charges,
  (SELECT count(*) FROM tenants WHERE active AND billing_status = 'trial'
     AND trial_ends_at < now()) AS expired_trials,
  (SELECT count(*) FROM tenants WHERE active AND billing_status <> 'cancelled'
     AND cancellation_effective_at <= CURRENT_DATE) AS due_cancellations;
SQL
```

- `LLEN celery` of at most one night (one message per beat entry) or
  `due_charges` at 0: let it drain.
- Several nights queued and `due_charges` above 0: the owner decides before
  merging `stg -> main`. The expiry does not help here, since these copies have
  none. Letting it drain charges those tenants now, once per approved card and
  up to N times per declining one. Emptying the list first
  (`redis-cli -n 0 DEL celery`, only after the `LRANGE` count shows nothing but
  the `CELERY_BEAT_SCHEDULE` tasks and `celery.backend_cleanup`) skips the
  catch-up at deploy time; the next nightly run
  does the same work once, since every job recomputes from the database. Both
  are billing decisions and a destructive Redis write; this guide does not make
  them.

After the deploy, `docker exec terracore-celery celery -A config inspect
active_queues` must list `celery` and `default`, `LLEN celery` must fall to 0,
and `docker compose -f backend/docker-compose.prod.yml logs celery | grep
BILLING_DOUBLE_PAYMENT` should be empty (§ Troubleshooting).

**Staging.** `deploy-stg.sh` recreates `web`, `scheduler`, `celery`
and `celery-beat` from the pulled image on every redeploy, like `deploy.sh`, so the stg worker picks up
`-Q celery,default` and the beat expiry on the first stg deploy after this
change. Before it, the script only recreated `web` and `nginx`, and a stg stack
last deployed by the old script keeps the old worker (`-Q default`) and a beat
without `expire_seconds` until it is redeployed. A plain `up -d` from
`deploy-on-dispatch.yml` is not enough for the beat: it recreates a service
with the image it already has, and that old image writes its schedule back to
the `PeriodicTask` rows without expiry on every start. To fix a stack by hand
without a full redeploy:
`docker compose --env-file backend/.env.stg -f backend/docker-compose.stg.yml up -d --no-deps celery celery-beat scheduler`.
The drain above happens when the worker restarts.

**Removing `default`.** Once both of these hold in prod and in stg:

1. `LLEN default` is 0, and
2. no row of the `django_celery_beat_periodictask` query above has `default` in
   `queue`, `exchange` or `routing_key`. Rows named like a `CELERY_BEAT_SCHEDULE`
   key are rewritten from the settings (queue included) every time beat starts,
   so a hand-set queue only survives on rows created elsewhere, for example
   from `/lw-console/`. A row that names `default` has to be cleared there
   first, by hand.

Then change `-Q celery,default` to `-Q celery` in `docker-compose.prod.yml` and
`docker-compose.stg.yml` in a PR (drop the transition comment above the
command; `tests/test_celery_queues.py` keeps passing because nothing routes to
`default`) and deploy.

### Moving production to the isolated stack

One-time operation. Until 2026-09 the production stack ran in the compose project
`backend` (derived from the directory name), with the volumes
`backend_postgres_data` and `backend_media_data` and the network
`backend_default`. `docker-compose.prod.yml` now pins `name: terracore-prod` and
its own volume and network names (§ Isolation from other projects), and
`deploy.sh` refuses to run while `terracore-web` still belongs to another project.
The move recreates every production container and copies the data into the new
volumes. It needs a maintenance window of a few minutes. The old volumes are not
touched, so they are the rollback.

The founder decided on 2026-10-01 that production starts with an empty database. That
decision uses the variant "Starting empty" below, which skips the copy of step 3.

Preconditions:

- The change is on `main`, and no CD Production or front dispatch run is in progress.
- `deploy` is logged in to GHCR: `docker manifest inspect` of the digest in `.env`
  answers as `deploy`.
- Room on disk for a second copy of both volumes (`docker system df -v`).

Run everything as `deploy` on the VPS, from `/opt/terracore/production`.

1. Record the current state and take a fresh dump while the database is up:

   ```bash
   docker ps --filter label=com.docker.compose.project=backend --format '{{.Names}}' | sort
   bash ops/backup-pg.sh          # prints the file it wrote; check the size
   docker exec terracore-web python manage.py shell -c \
     "from django.contrib.auth import get_user_model; from core.models import Tenant; print(Tenant.objects.count(), get_user_model().objects.count())"
   ```

2. Stop the legacy containers, the database last so Postgres shuts down cleanly.
   Nothing is removed yet:

   ```bash
   docker stop terracore-nginx terracore-front terracore-celery-beat terracore-celery \
     terracore-scheduler terracore-web terracore-redis
   docker stop -t 60 terracore-db
   ```

3. Create the new volumes and copy the data into them. The subshell stops at the
   first error. A volume that already exists is accepted only if it is empty
   (compose creates named volumes on any `up`, so a failed earlier run can leave
   an empty one); one with data in it stops the copy:

   ```bash
   (
     set -e
     for v in terracore_prod_postgres_data terracore_prod_media_data; do
       if docker volume inspect "$v" >/dev/null 2>&1; then
         docker run --rm --entrypoint sh -v "$v":/v:ro postgres:16-alpine \
           -c 'test -z "$(ls -A /v)"' \
           || { echo "$v exists and is not empty: stop and check it" >&2; exit 1; }
       else
         docker volume create "$v"
       fi
     done
     docker run --rm --entrypoint sh -v backend_postgres_data:/from:ro \
       -v terracore_prod_postgres_data:/to postgres:16-alpine -c 'cp -a /from/. /to/'
     docker run --rm --entrypoint sh -v backend_media_data:/from:ro \
       -v terracore_prod_media_data:/to postgres:16-alpine -c 'cp -a /from/. /to/'
   )
   ```

   Check both copies before going on; each command must print `identical`:

   ```bash
   docker run --rm --entrypoint sh -v backend_postgres_data:/a:ro \
     -v terracore_prod_postgres_data:/b:ro postgres:16-alpine \
     -c 'diff -rq /a /b && echo postgres: identical'
   docker run --rm --entrypoint sh -v backend_media_data:/a:ro \
     -v terracore_prod_media_data:/b:ro postgres:16-alpine \
     -c 'diff -rq /a /b && echo media: identical'
   ```

4. Remove the stopped legacy containers. Never with `-v`: the old volumes stay.
   Redis has no volume, so the Celery tasks it still held are dropped; beat
   publishes the next ones on schedule.

   ```bash
   docker rm terracore-nginx terracore-front terracore-celery-beat terracore-celery \
     terracore-scheduler terracore-web terracore-redis terracore-db
   ```

5. Deploy by re-running the failed CD Production run of `main` (or with the next
   push to `main`). Its `image` job already pushed the image, and re-running only
   the failed `deploy` job reuses that digest. `deploy.sh` finds no `terracore-web`,
   takes the first-deploy path (pull, build nginx, record the digest, `up -d`,
   health, `migrate`) and everything starts under
   `terracore-prod`. If a hand-made nginx configuration existed in the legacy
   container (for example a shared front-door config), it is not carried over: the
   new `nginx` serves only `backend/nginx/nginx.prod.conf`.

6. Verify: every container carries the label `com.docker.compose.project=terracore-prod`;
   `docker volume ls` lists the two `terracore_prod_*` volumes; the counts printed
   in step 1 are the same; `https://terracoreapp.co/api/v1/health/` answers; and
   `docker exec terracore-celery celery -A config inspect active_queues` lists
   `celery` and `default` (§ Celery queues).

7. Keep `backend_postgres_data`, `backend_media_data` and the network
   `backend_default` for a few days. Remove them only after the new stack has
   completed a nightly backup, and only with an explicit decision: removing a
   volume is irreversible (`docker volume rm backend_postgres_data
   backend_media_data`, then `docker network rm backend_default` if it is empty).

#### Starting empty (decided 2026-10-01)

Production does not carry the old data over. Run the steps above with these
differences:

- Step 1 still runs. The dump and the counts are the record of what stays in the old
  volumes (one tenant and one user on 2026-09-30) and a good input for the first restore
  test (PRODUCTION_READINESS.md § 5).
- Step 2 and step 4 run as written: the legacy containers are stopped and then removed,
  never with `-v`.
- Step 3 does not run. Instead, before step 5, check that no `terracore_prod_*` volume
  holds data: `docker volume ls --filter name=terracore_prod_` should list nothing. A
  volume that already exists with data would be adopted by the new stack as is. If one
  is there and empty, it is fine (compose creates named volumes on any `up`).
- Step 5 is the same first-deploy path staging took on 2026-10-01: pull, build nginx,
  record the digest, `up -d` (which creates the two volumes and the network empty),
  wait for `web`, `migrate` from `core.0001`, health.
- Step 6 changes the comparison. The counts are `0 0`, not those of step 1.
  `docker exec terracore-web python manage.py showmigrations finance facilities billing
  accounts` must show every migration applied, and the volumes `terracore_prod_*` must
  have the day's `CreatedAt`.
- The first account is created by signing up on the app. The panels at `/console/` and
  `/lw-console/` need a superuser, which an empty database does not have; create one
  with `docker exec -it terracore-web python manage.py createsuperuser` (the command
  the README uses locally; it has not been run in production). Both panels stay closed
  to the internet and are reached through an SSH tunnel.
- Step 7 changes: the founder decided on 2026-10-01 that the old volumes are removed
  too, so there is no waiting period. After the checks of step 6 pass, and only with a
  separate written confirmation, remove them by name, one by one:
  `docker volume rm backend_postgres_data`, `docker volume rm backend_media_data`, and
  `docker network rm backend_default` if it has no endpoints. Never `prune`. That is
  irreversible and the founder can postpone it; until it runs they hold the only copy of
  the old data besides the dump of step 1 and are the rollback.

Rollback, while the old volumes are untouched: stop and remove the new containers
(`docker compose -f backend/docker-compose.prod.yml down`, without `-v`) and
redeploy the previous `main` commit with its own compose file, which still uses
`backend_postgres_data` and `backend_media_data` (see the manual rollback runbook
in `lumina-w/luminaw-os`, `docs/products/terracore/rollback-main-2026-09-26.md`). With an empty start, anything created in the new stack after the
move (sign-ups, payments) is not in those volumes and is lost on a rollback.

Staging has been isolated since it was created, but its TLS files used to live in
`/home/deploy/certs-stg`. Before this change reaches `stg`, copy them:
`install -d -m 750 /opt/terracore/certs && cp -a /home/deploy/certs-stg
/opt/terracore/certs/staging`. The next `up -d` of the staging stack mounts the
new path, and Docker would create it empty if it did not exist, leaving nginx
without certificates. Remove `/home/deploy/certs-stg` once staging has been
redeployed and answers.

### SSL renewal (automatic)

`certbot.timer` (systemd, runs as root) calls `certbot renew` twice a day, and a
certificate is renewed 30 days before it expires. The `app.terracoreapp.co`
certificate must use the **webroot** method. `--standalone` needs port 80 free
and the production `nginx` holds it, so a standalone renewal would fail until
the certificate expires. `nginx` answers the challenges from `/opt/terracore/acme`
(mounted as `/var/www/certbot`, see `nginx.prod.conf`), on port 80 and on 443
because a redirect to HTTPS in front of the origin makes the validator ask again.

Switch an existing certificate once, after the stack is up. This does not issue a
new certificate: `certbot reconfigure` updates the renewal file and proves the new
setup with a dry run. The directory must exist before the stack starts (Docker would
create it owned by root):

```bash
sudo install -d -o deploy -g deploy -m 755 /opt/terracore/acme
sudo certbot reconfigure --cert-name app.terracoreapp.co \
  --authenticator webroot --webroot-path /opt/terracore/acme \
  --deploy-hook 'docker exec terracore-nginx nginx -s reload'
sudo grep -E '^(authenticator|webroot_path|renew_hook)' \
  /etc/letsencrypt/renewal/app.terracoreapp.co.conf
```

The deploy hook reloads `nginx` after each renewal so it serves the new files
(`/etc/letsencrypt` is mounted from the host). Verify, and force a renewal when
needed, with:

```bash
sudo certbot renew --cert-name app.terracoreapp.co --dry-run
sudo certbot renew --cert-name app.terracoreapp.co --force-renewal   # reloads nginx via the hook
```

## Shared edge

Production no longer publishes 80/443. The VPS runs a neutral reverse proxy,
`shared-edge` (`/opt/shared-edge`, its own compose project, official nginx image by
digest, owned by root), which serves every product on the host: it terminates TLS,
answers ACME challenges, redirects HTTP to HTTPS, resolves `CF-Connecting-IP` and
rejects unknown hosts (444 / TLS handshake rejected). It proxies
`app.terracoreapp.co` to `terracore-production-nginx:80` on the `terracore-edge`
network. Staging is not behind the edge: it keeps `2053:443` and its own certificate.

- **Network.** `terracore-edge` is created once by root with a fixed subnet and is
  `external` in `docker-compose.prod.yml`. `deploy.sh` stops before touching anything
  if it is missing:
  `docker network create --subnet 172.30.10.0/24 terracore-edge`
- **Real client IP.** `nginx.prod.conf` trusts `X-Real-IP` only from
  `172.30.10.0/24`; the edge always overwrites that header. If the subnet changes,
  both must change together. Without it every request comes from the edge: login
  rate limits are shared and the private-range allow lists of `/console/` and
  `/lw-console/` let the internet in.
- **Health check.** `deploy.sh` checks `/api/v1/health/` inside the nginx container
  on plain :80 with `Host: app.terracoreapp.co`, so a deploy does not depend on the
  edge being up.
- **Certificate.** `app.terracoreapp.co` renews by webroot `/opt/shared-edge/acme`
  with the deploy hook `docker exec shared-edge nginx -s reload`. The production
  nginx no longer mounts `/etc/letsencrypt` or `/opt/terracore/acme`, and the
  "SSL renewal" steps above that name `terracore-nginx` apply only to the setup
  before the edge.
- **Cutover and rollback.** See `/home/deploy/vps-coordination/shared-edge-proposal.md`.
  Record the deployed sha before the window; rollback is `docker compose -p
  shared-edge down` plus re-running the production CD on that sha.

## Container Architecture

```
Internet → Nginx (:80/:443)
              ↓ proxy_pass
           web (Gunicorn :8000)         front (SPA :80)
              ↓
           db (PostgreSQL :5432, internal only)
              ↑
           scheduler (apscheduler), celery (worker), celery-beat
              ↓
           redis (:6379, internal only): broker + result backend (database 0)
```

`web` also talks to `redis`, on database 1: the shared cache that holds the
throttle counters (§ Shared cache (throttle counters)).

`celery-beat` enqueues the billing jobs defined in `CELERY_BEAT_SCHEDULE`
(`config/settings/base.py`): monthly charges at 02:00, trial expiry checks at
01:00 and scheduled cancellations at 03:00, all in `America/Bogota`. They go
to the `celery` queue, which the `celery` worker consumes (§ Celery queues). The
`scheduler` container is a separate, older mechanism (`django-apscheduler`) and
still runs alongside it.

Beat also runs the trial notices at 04:00 `America/Bogota`
(`billing.tasks.check_trial_notifications`, a wrapper around the
`check_trial_notifications` management command). Every `CELERY_BEAT_SCHEDULE`
entry carries `"options": {"expire_seconds": 43200}`, so each message beat
publishes expires 12 hours later: a copy no worker consumed in time is
discarded when a worker reads it, instead of running next to the following
night's copy (a declined card keeps `next_billing_date` in the past, so every
extra copy of the monthly dispatcher charged it again). The key is
`expire_seconds` because beat runs `DatabaseScheduler`, which stores it in
`PeriodicTask.expire_seconds` and rewrites it on every start; Celery's own
`expires` option is dropped when the entry is copied to the database. Only
messages published after this change carry the expiry: anything already queued
has none and still runs when a worker reads it.

Nginx serves:
- `/api/v1/*` → proxied to `web:8000`
- `/static/*` → WhiteNoise via `web:8000`
- `/` → proxied to `front:80` (the `terracore-front` image, pulled from GHCR)

## Troubleshooting

**Migrations fail on startup:** Run `docker compose exec web python manage.py showmigrations` — check for unapplied migrations.

**502 Bad Gateway:** Web container not healthy. Check `docker compose logs web`.

**SSL errors:** Check cert expiry: `openssl x509 -in /etc/letsencrypt/live/app.terracoreapp.co/cert.pem -noout -dates`.

**DB connection refused:** Check `DB_HOST=db` in `.env` (not `localhost` in Docker Compose).

**Login, register or password recovery answer 500 while the rest of the API works:**
`web` cannot reach the Redis that holds the throttle counters. Check that the
`redis` container is up and that `CELERY_BROKER_URL` (or `CACHE_URL`, if set) names
it (`redis://redis:6379/0`, not `localhost`). See § Shared cache (throttle counters).

**Double payment (billing):** a charge given up as failed that Wompi approves
late, after its retry was already approved, means the customer paid twice for
the same period. Nothing is refunded or voided automatically (there is no Wompi
refund integration): the backend logs one `error` line tagged
`BILLING_DOUBLE_PAYMENT` with the tenant, both payment ids, their Wompi
references and transactions, amounts and periods. The same marker, with
`covered_by=license` and the license id instead of a second payment, flags a
charge left `pending` before the tenant activated a license and approved by
Wompi afterwards: the customer paid for a period the license already covers.
The payment is recorded as approved, but the tenant stays on its license
(no `next_billing_date`, no monthly charges). The lines come from the webhook
(`web`) or, for a charge Wompi approves on the spot, from the Celery worker
(`celery`), so search both:

```bash
docker compose -f backend/docker-compose.prod.yml logs web celery | grep BILLING_DOUBLE_PAYMENT
```

Resolve it by hand with the customer (a refund through Wompi or a credit),
outside the backend. These lines only live as long as the container, and only
within its last 50 MB of log: search them before a deploy recreates it
(§ Monitor logs, Retention).

**Trial tenants with no trial end date:** no longer possible. `Tenant.trial_ends_at` used to be
set only by the first card, so a tenant that signed up without a license and never added one
stayed `trial` with `trial_ends_at` NULL, never expired and never became read-only. The data
migrations `core/0009_backfill_trial_ends_at` and `core/0014_tenant_trial_has_end_date` gave every
such tenant 14 days from the day they ran, `Tenant.save` opens the trial of any new `trial` row,
and the `tenant_trial_has_end_date` check constraint rejects one without a date (`docs/API.md`,
Billing, "Fin de la prueba"). Deploying `core/0014` therefore starts a 14-day countdown, then
read-only, for every account that had none.

**`Deploy updated front image` fails with `Permission denied`:** at the `cd`,
check that `/opt/terracore` and the checkout are `755`. On `.env` or `.env.stg`,
the runner's ACL entry is missing or its mask was reset by a later `chmod`
(`getfacl -p` must show `user:gh-runner:rw-`); see § Runner permissions
(`gh-runner`). With `error from registry: unauthorized` at `docker compose up`,
the runner has no GHCR login (same section).
