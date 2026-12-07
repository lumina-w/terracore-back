# Production readiness

Last updated: 2026-11-17

Checklist to get production ready to open without opening it. Nothing here moves or
restarts production. Opening it needs the founder's written confirmation and a
maintenance window of 15 to 20 minutes. The commands live in
[DEPLOYMENT.md](DEPLOYMENT.md), mainly § Moving production to the isolated stack;
this file says what has to be true first, who decides each item, and what is still
open.

Status as of 2026-10-01 (the application items of § 4, § 6 and § 8 were updated on
2026-10-04 for what reached `dev` on 2026-10-03 and 2026-10-04), with the read-only inventory of production taken on 2026-09-30
(11:07 p.m. Colombia). Tick an item only when it was checked, and write the date.

## 1. Where things stand

- **Staging** runs the whole new flow end to end: the image is built, scanned with
  Trivy and pushed to GHCR by CI, and `deploy-stg.sh` deploys it by digest into the
  isolated stack. Reachable at `https://stg.terracoreapp.co`. On 2026-10-01 it was
  rebuilt from zero: everything old was removed, then a manual CD Staging run took the
  first-deploy path (pull, build nginx, `up -d`, wait for `web`, `migrate` on an empty
  database, health on the first attempt). The read-only check on the VPS found the 8
  containers running, the new volumes and network created that day, all migrations
  applied, 0 tenants and 0 users, and production unchanged. That is the path
  production takes on its first deploy.
- **Production starts with an empty database** (founder's decision, 2026-10-01), and
  the old volumes are removed too once the new stack checks out. See § 2 and
  DEPLOYMENT.md § Moving production to the isolated stack, variant "Starting empty".
- **Production** runs, as of the 2026-09-30 audit, as the legacy compose project
  `backend` with containers built on the host and the volumes
  `backend_postgres_data` and `backend_media_data`. It has not been moved.
- **`main` is behind `stg`.** On `terracore-back`, `main` has no digest support in
  `deploy.sh`, no `image` job in `cd-production.yml` and no `name:` in
  `docker-compose.prod.yml`. On `terracore-front`, `main` differs from `stg` in
  about 100 files. Both promotions (`stg -> main`) are made by hand by the founder.
- **What the first push to `main` does.** It builds and pushes the image, and its
  `deploy` job then stops at the project guard of `deploy.sh` (`terracore-web` still
  belongs to the project `backend`). That red `deploy` job is the expected result
  until the move runs.

### Production inventory (read-only, 2026-09-30)

- **Containers.** Eight, all `running`, in the compose project `backend`; no container of
  another project. `web`, `celery`, `celery-beat` and `scheduler` are local `backend-*`
  images started on 2026-09-19, eleven days older than the code now in `stg`. `nginx`
  started on 2026-09-29. `front` runs
  `ghcr.io/lumina-w/terracore-front@sha256:444bd10e...19ee`.
- **Data.** `backend_postgres_data` 68.57 MB, `backend_media_data` 0 B, one tenant and
  one user. 82 GB free of 96 GB.
- **Migrations.** `finance` is at `0004` and `facilities` at `0003`: `finance 0005` and
  `facilities 0004` run in production for the first time on the move.
- **Not in that inventory.** `dev` now also carries `crops` `0002_add_hortalizas_crop_type`
  and `notifications` `0007_notification_preference_whatsapp`, which run in production for
  the first time on the move, on an empty database (§ 4).
- **Celery.** `LLEN celery` is 60 and `LLEN default` is 0. Most likely stale beat tasks
  (the old workers consume `default`, beat publishes to `celery`); they were not
  inspected by name. The new workers consume both queues and would run all 60 on their
  first start. The move recreates Redis without a volume, which drops them.
- **Backups.** Cron `0 2 * * *` of `deploy` runs `/opt/terracore/production/ops/backup-all.sh`
  (the server clock is UTC, so 9:00 p.m. Colombia). Last run 2026-10-01 02:00 UTC: a
  24 KB dump, an empty media tar, offsite skipped. The checkout still holds the old
  scripts, which write to `/opt/backups/{postgres,media}`; `/opt/backups/terracore` does
  not exist yet. `rclone` is not installed. No evidence of a restore.
- **Certificates.** `app.terracoreapp.co` expires on 2026-12-14. Its renewal file says
  `authenticator = standalone` with no hooks, so the renewal will fail while nginx holds
  port 80. `/opt/terracore/acme` exists (`deploy:deploy`, 755) and `certbot.timer` is
  active. The same certbot also holds the `app.okroot.co` certificate of another project.
- **nginx.** One `server_name`, `app.terracoreapp.co`, and one certificate. The apex
  `terracoreapp.co` has no `server_name`: the default server answers it (health 200).
- **`.env`.** Every key of `backend/.env.example` present, none extra; real Wompi
  production keys (`pub_prod_`, production API); `BACK_IMAGE_TAG` absent (production
  still builds on the host); `FRONT_IMAGE_TAG` is a GHCR digest and
  `docker manifest inspect` resolves it as `deploy`.
- **Checkout.** `/opt/terracore/production` is on `main` at `2cb2bbc` (2026-09-23).
- **Email.** Production and staging both send through Brevo's SMTP relay
  (`smtp-relay.brevo.com:587`), with the same SMTP login and different SMTP passwords.

## 2. Decisions only the founder can make

- [x] **What "from scratch" means for the production database.** Decided on
  2026-10-01: production starts with an empty database, and the one tenant and one user
  of 2026-09-30 are not carried over. The move does not copy the data, so during the
  window the old volumes `backend_postgres_data` and `backend_media_data` stay untouched
  as the rollback and as the only copy of that data.
- [x] **What happens to the old volumes.** Decided on 2026-10-01: they are removed too
  ("everything from zero", production only; staging was already rebuilt). It happens at
  the end of the window, after the checks of the runbook's step 6 pass, and only with a
  separate written confirmation in the VPS session, because `docker volume rm` is
  irreversible. The founder can postpone that last step; until it runs, the volumes are
  the rollback. The dump taken in step 1 stays on disk.
- [ ] **The maintenance window** (15 to 20 minutes) and its date.
- [ ] **Offsite backups.** Pick a provider for the rclone copy, or accept disk-only
  backups for the launch. See § 5.
- [ ] **Email.** Both stacks send through Brevo's SMTP relay (password recovery, email
  confirmation, trial notices). Configure SPF, DKIM and DMARC for the domain, and decide
  whether staging and production keep sharing one Brevo account (they share the SMTP
  login; the passwords differ).
- [ ] **Wompi production credentials** and the production webhook URL. Since 2026-11-12 the
  backend also needs `WOMPI_INTEGRITY_SECRET` (`prod_integrity_...`, a third secret next to
  the private key and the events secret; DEPLOYMENT.md § Wompi payments). Without it no
  charge is sent and nobody is marked `past_due`, but nobody is charged either.
- [ ] **Wompi card billing confirmed in the sandbox.** The payment source flow (2026-11-12)
  was built from the Wompi documentation and tested with mocked HTTP only: no request has
  reached Wompi. Before charging real cards, run it once in staging with sandbox keys and
  confirm, in this order:
  1. `GET /merchants/info` with the `x-merchant-public-key` header answers from the browser
     (CORS preflight for that header) and the card form shows both documents.
  2. A sandbox card saves: `POST /payment_sources` answers `AVAILABLE` with an integer `id`.
     Note what a card that needs 3-D Secure answers (`PENDING` is refused today).
  3. A charge with `payment_source_id`, `signature` and `recurrent: true` is accepted
     **without** `acceptance_token` / `accept_personal_auth`. The documentation is not
     consistent about it; if Wompi requires them, the charge is answered `422` and the worker
     logs `BILLING_WOMPI_MISCONFIGURED` (nobody is marked `past_due`).
  4. What Wompi answers to a wrong signature and to a charge on a voided payment source
     (only `401` and `422 INPUT_VALIDATION_ERROR` are treated as our own fault).
  5. A real `transaction.updated` event passes the checksum: `timestamp` at the root, the
     `properties` it carries, and whether the hex comes in upper or lower case. The checksum
     printed in the documentation's example is not the SHA256 of its own example string, so
     only a real event settles it.
  6. `poll_pending_payments` resolves a payment whose webhook was dropped on purpose, and
     the shape of `GET /transactions/{id}` (`status`, `reference`).
  7. Replacing and removing a card voids the old source (`PUT /payment_sources/{id}/void`).
- [ ] **Cards saved before payment sources.** Any `payment_methods` row with
  `wompi_payment_source_id IS NULL` cannot be charged any more: on its next billing date
  that tenant becomes `past_due` (read-only) until the admin enters the card again. Count
  them and warn those customers before the deploy (query in DEPLOYMENT.md § Wompi payments).
- [ ] **Monitoring and alerts.** None exist today (no Sentry, no uptime service).

## 3. GitHub settings (founder: Claude has no admin on the repositories)

- [ ] `TERRACORE_REPO_PATH` is `/opt/terracore/production`. It is a repository
  variable; if the `production` Environment also defines it, that value wins.
- [ ] The `production` Environment of `terracore-back` does not reject the `deploy`
  job (both `cd-production.yml` and `deploy-on-dispatch.yml` pin it). The
  `production` Environment of `terracore-front` is known to reject jobs outright, which is why
  its publish job does not pin it (see that repo's `CLAUDE.md`). Check the
  protection rules of both before the day.
- [ ] `terracore-front` repository secrets for the production build:
  `VITE_API_URL=https://terracoreapp.co/api/v1`, `VITE_GOOGLE_OAUTH_CLIENT_ID`,
  `VITE_WOMPI_PUBLIC_KEY` (a `pub_prod_` key) and `VITE_WOMPI_BASE_URL`.
- [ ] `/usr/local/sbin/terracore-deploy` and `/etc/sudoers.d/terracore-deploy` are
  installed from the current `deploy/runner/` (`docs/DEPLOYMENT.md § Deploy runner`) and
  `TERRACORE_BACK_DISPATCH_TOKEN` of the front is valid.
- [ ] The Google OAuth client lists `https://app.terracoreapp.co` as an authorized
  JavaScript origin.

## 4. Database

- [x] Free disk for a second copy of both volumes: 82 GB free, the volumes hold about
  69 MB (2026-09-30).
- [ ] Row counts of tenants and users recorded right before the move (1 and 1 on
  2026-09-30). The new stack starts empty, so after the move the counts must be 0 and 0;
  the recorded ones say what was left behind.
- [ ] A fresh dump taken right before the move (runbook step 1) and its size
  checked. It is the only portable copy of the data that is not carried over, and it
  can feed the restore test in § 5.
- [ ] The old volumes stay untouched during the move as the rollback. Per the decision
  of 2026-10-01 they are removed at the end of the window, after step 6 passes, with a
  separate written confirmation (§ 2). The new stack has no nightly backup yet at that
  point and holds no data, so after that step nothing but the step 1 dump is left of
  the pre-move data.
- [ ] No `terracore_prod_*` volume exists with data before the move (the empty start
  relies on the first deploy creating them; one that already holds data would be
  adopted as is). `docker volume ls --filter name=terracore_prod_` is empty.
- [x] The migrations `finance 0005` and `facilities 0004` ran in staging on
  2026-09-30, and on an empty database in the staging first deploy of 2026-10-01
  (every migration from `core.0001` to `token_blacklist.0013` applied). In production
  they run on the first deploy, also on an empty database. They are laxer than the
  constraints they replace; reversing them once data exists can fail if an active and a
  deleted record share a name in the same tenant (the detection SQL is in back #222).
  Rolling back to the old volumes does not reverse them: those volumes were never
  migrated by the new code.
- [ ] The migrations `crops 0002` and `notifications 0007` (Hortalizas crop type and the
  WhatsApp preference fields) are applied in staging once `dev` is promoted to `stg`
  (`deploy-stg.sh` runs `migrate`), before the same code reaches `main`. `crops 0002` only
  changes the allowed values of `Crop.type`; `notifications 0007` adds a nullable
  `whatsapp_sent_at` column and the `notification_preferences` table.
- [ ] The data migrations of the app improvements are applied in staging before `main`:
  `core 0014` gives every `trial` tenant without an end date 14 days from the deploy (then
  read-only), `inventory 0020` renames duplicate live tool codes with a `-2`, `-3`... suffix,
  and `animals 0017`, `crops 0005`/`0007`, `finance 0009`, `health 0015` and `production 0012`
  backfill existing rows. The first deploy also creates the `private_media` volume (`web` only).
- [ ] The 60 messages waiting in the `celery` queue: the move drops them with Redis
  (no volume). If the stack were ever restarted without the move, the new workers would
  run all of them; with `charge_single_tenant` among them, a card would be charged once
  per copy. Beat publishes the next ones on schedule. With an empty database there is
  no tenant to charge once the move is done.

## 5. Backups

- [x] The cron entry is installed and ran last on 2026-10-01 02:00 UTC with a clean
  `/var/log/terracore-backup.log` (verified 2026-09-30).
- [ ] After the checkout moves to the new code, one nightly run lands in
  `/opt/backups/terracore/{postgres,media}/daily` (the old scripts write to
  `/opt/backups`, which stays as it is). Re-run `./ops/install-cron.sh --dry-run` to
  check the entry still points at `/opt/terracore/production`.
- [ ] **A restore was tested.** No evidence of a restore on this server (2026-09-30).
  Test into a throwaway container, never inside the production database container:

  ```bash
  cd /opt/terracore/production
  set -a; source backend/.env; set +a
  LATEST=$(ls -t /opt/backups/terracore/postgres/daily/*.sql.gz | head -1)
  docker run -d --name terracore-restore-test -e POSTGRES_USER="$DB_USER" \
    -e POSTGRES_PASSWORD=throwaway -e POSTGRES_DB="$DB_NAME" postgres:16-alpine
  until docker exec terracore-restore-test pg_isready -U "$DB_USER"; do sleep 2; done
  gunzip -c "$LATEST" | docker exec -i terracore-restore-test \
    psql -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 -q
  docker exec terracore-restore-test psql -U "$DB_USER" -d "$DB_NAME" \
    -c 'SELECT count(*) FROM tenants;'
  docker rm -f terracore-restore-test
  ```

  The count must match the tenants in the database the dump came from. Production
  starts empty, so a nightly dump taken before anyone signs up proves little; the dump
  of runbook step 1 holds the pre-move tenant and is a better input for the first test.
  Record the date of the test here.
- [ ] The media backup (`ops/backup-media.sh`) produced a tar and it lists correctly
  (`tar tzf`).
- [ ] Offsite copy: decided (§ 2) and, if on, `rclone` installed (it is not),
  `BACKUP_OFFSITE_ENABLED=true` and a working remote. It fails loudly when
  misconfigured, so test it once.
- `deploy.sh` also dumps the database before every migration; that dump is in
  addition to the nightly one.

## 6. Deploy path

- [x] `deploy` is logged in to GHCR (2026-09-30) and can pull the private packages.
  `gh-runner` keeps no login: `deploy-on-dispatch.yml` logs in per job with its
  `GITHUB_TOKEN` (`packages: read`), which needs the `terracore-front` package to
  grant `terracore-back`'s Actions Read access.
- [x] `gh-runner` permissions match DEPLOYMENT.md § Runner permissions (verified
  2026-09-30). The first front dispatch to production without the old extra ACL
  entries is still untested.
- [x] `FRONT_IMAGE_TAG` in the production `.env` is a GHCR digest of `terracore-front`
  (`sha256:444bd10e...19ee`, the 2026-09-19 build) and `docker manifest inspect` resolves
  it as `deploy` (2026-09-30). The front dispatch replaces it with the digest of the
  new `main` build.
- [x] `BACK_IMAGE_TAG` is not in the production `.env` yet; the first deploy writes it.
  Every key of `backend/.env.example` is present and none is extra (2026-09-30).
- [ ] `backend/.env.example` and `.env.stg.example` gained the `WHATSAPP_*` keys on
  2026-10-03, after the check above that found no key missing. They default to off
  (`WHATSAPP_ENABLED=False`), so a `.env` without them still starts and sends nothing.
  Add them when the owner finishes the Meta setup (DEPLOYMENT.md § WhatsApp notifications).
- [x] The production `.env` has its own `SECRET_KEY` and `DB_PASSWORD`, different from
  staging (compared by hash, 2026-09-30). Staging also has its own Google OAuth client,
  Wompi keys, Wompi webhook secret and Brevo API key.
- [ ] No other CD Production or front dispatch run is in progress on the day.
- [ ] Rollback rehearsed on staging: deploy a new digest, then
  `bash deploy-stg.sh sha256:<previous digest>`. It needs two images, so it can only
  be done after the second staging deploy.
- Merge order on the day, to avoid a front dispatch finding a half-moved stack:
  back first, check on the VPS that the checkout moved (`git log -1` in
  `/opt/terracore/production`), then front, then the runbook steps. A front dispatch that arrives
  before the move records the new front digest in `.env` and may fail at
  `up -d` because the new compose requires `BACK_IMAGE_TAG`; that failure leaves
  the running legacy stack untouched, but do not rely on it, move in one sitting.

## 7. TLS, nginx and Cloudflare

- [x] `/opt/terracore/acme` exists and belongs to `deploy` (755), so Docker will not
  create it as root (2026-09-30).
- [ ] After the move, the `app.terracoreapp.co` certificate is switched to the
  webroot method and `certbot renew --dry-run` passes (DEPLOYMENT.md § SSL
  renewal). Its renewal file says `authenticator = standalone` with no hooks
  (2026-09-30). The certificate expires on 2026-12-14 and certbot starts renewing 30
  days before, around 2026-11-14; a standalone renewal fails while any nginx holds
  port 80, and the production nginx always does. Use `--cert-name
  app.terracoreapp.co` and never touch the `app.okroot.co` certificate in the same
  certbot.
- [x] The production nginx becomes TerraCore-only. Its only `server_name` is
  `app.terracoreapp.co` and there is no container of another project (2026-09-30).
- [ ] Cloudflare: `app.terracoreapp.co` and `terracoreapp.co` are proxied with SSL
  mode Full, and the only Origin Rule is the staging one (`Hostname equals
  stg.terracoreapp.co`).
- [ ] Decide whether to restrict port 2053 to Cloudflare's ranges in the provider
  firewall (otherwise staging may also answer directly on the VPS IP at 2053; nobody has
  checked).

## 8. Known gaps in the application and the edge

Open items, owned by the code, not by the VPS. They are not blockers by themselves;
the founder decides which ones close before the first customer.

- nginx does not restore the real client address behind Cloudflare, so its rate
  limits see Cloudflare's edge IPs.
- No catch-all `default_server` for unknown Host headers.
- `charge_single_tenant` is not idempotent per day: an accumulated queue charges a
  card again for every extra copy of the task.
- WhatsApp alerts are built but off until the owner completes the Meta setup, and the Meta
  delivery-status webhook (delivered, read, failed) does not exist.
- The vaccine `supply_used` finding (the field accepts deleted supplies).
- The recreate-or-reload comparison of nginx in the deploy scripts (an image ID against
  `compose images -q`) may always report "changed". The next staging deploy log
  settles it: if it says `nginx image changed` with no nginx change, it is a bug.

- `backend/.env.stg.example` lacks `ALLOWED_HOSTS`, which `config/settings/base.py`
  reads without a default (`staging.py` then overrides it). The real `.env.stg` has it;
  a new one made from the example would fail at start. `.env.example` still shows Gmail
  values for the SMTP settings, while both stacks use Brevo.
- The staging front serves production's canonical, Open Graph and `robots.txt`
  (`https://app.terracoreapp.co/`), so a crawler can take staging for a duplicate.
- The front links the landing at `terracoreapp.co` and calls the API at
  `terracoreapp.co/api/v1`, while the VPS nginx has no `server_name` for the apex and
  answers it from the default server. Confirm how the apex is routed in Cloudflare
  before touching the `server_name` list.

The product items still pending are listed in [roadmap-2026-12-03.md](roadmap-2026-12-03.md).

Details and file references: `docs/products/terracore/open-findings-2026-10-04.md` in `lumina-w/luminaw-os`.

## 9. The day (sequence, not for now)

1. The founder confirms in writing and the window starts.
2. Fresh backup (`./ops/backup-all.sh`) and the tenant and user counts. The data is not
   carried over (§ 2), so this dump and these counts are the record of what stays in
   the old volumes.
3. Merge `stg -> main` in `terracore-back` by hand. Wait for `CD Production`: `test`
   and `image` green, `deploy` stopped at the project guard.
4. Merge `stg -> main` in `terracore-front` by hand. Its `CD Production` publishes
   `main-<sha>` and dispatches the digest.
5. Run DEPLOYMENT.md § Moving production to the isolated stack, variant "Starting
   empty" (steps 1, 2, 4, 5 and 6; the copy of step 3 does not run).
6. Switch certbot to webroot (§ SSL renewal).
7. Verify: health through `https://terracoreapp.co/api/v1/health/`, the counts are 0
   and 0, every migration applied, a first sign-up on `https://app.terracoreapp.co`,
   Celery queues, a manual backup.
8. Remove the old volumes (`backend_postgres_data`, `backend_media_data` and, if empty,
   the network `backend_default`) only after step 7 passes and with a separate written
   confirmation. Decided on 2026-10-01; it can be postponed, and until it runs the old
   volumes are the rollback.

Rollback while the old volumes are untouched: DEPLOYMENT.md § Moving production to
the isolated stack, last paragraph.
