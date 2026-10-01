# Production readiness

Checklist to get production ready to open without opening it. Nothing here moves or
restarts production. Opening it needs the founder's written confirmation and a
maintenance window of 15 to 20 minutes. The commands live in
[DEPLOYMENT.md](DEPLOYMENT.md), mainly § Moving production to the isolated stack;
this file says what has to be true first, who decides each item, and what is still
open.

Status as of 2026-10-01. Tick an item only when it was checked, and write the date.

## 1. Where things stand

- **Staging** runs the whole new flow end to end: the image is built, scanned with
  Trivy and pushed to GHCR by CI, and `deploy-stg.sh` deploys it by digest into the
  isolated stack. Reachable at `https://stg.terracoreapp.co`.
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

## 2. Decisions only the founder can make

- [ ] **What "from scratch" means for the production database.** Keep the current
  data or start empty. It is not defined in any document, and emptying volumes is
  irreversible. The inventory counts tenants and users so the decision is made
  with numbers.
- [ ] **The maintenance window** (15 to 20 minutes) and its date.
- [ ] **Offsite backups.** Pick a provider for the rclone copy, or accept disk-only
  backups for the launch. See § 5.
- [ ] **Email provider.** Gmail SMTP today (password recovery, email confirmation,
  trial notices); the landing uses Brevo. Choose one and configure SPF, DKIM and
  DMARC for the domain.
- [ ] **Wompi production credentials** and the production webhook URL.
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
- [ ] `HOSTINGER_SSH_KEY` works for `deploy` on the VPS (the CD run prints the
  fingerprint of the key it uses) and `TERRACORE_BACK_DISPATCH_TOKEN` of the front
  is valid.
- [ ] The Google OAuth client lists `https://app.terracoreapp.co` as an authorized
  JavaScript origin.

## 4. Database

- [ ] Free disk for a second copy of both volumes (`docker system df -v`).
- [ ] Row counts of tenants and users recorded before the move, to compare after.
- [ ] A fresh dump taken right before the move (runbook step 1) and its size
  checked.
- [ ] The old volumes stay untouched as the rollback and are removed only after the
  new stack has completed a nightly backup, with an explicit decision.
- [x] The migrations `finance 0005` and `facilities 0004` ran in staging on
  2026-09-30. In production they run on the first deploy. They are laxer than the
  constraints they replace; going back can fail if an active and a deleted record
  share a name in the same tenant (the detection SQL is in back #222).
- Redis has no volume: Celery tasks it still holds are dropped by the move, and
  beat publishes the next ones on schedule.

## 5. Backups

- [ ] The cron entry is installed (`./ops/install-cron.sh`, run from
  `/opt/terracore/production`) and writes to `/opt/backups/terracore`.
- [ ] One nightly run was observed: files in `postgres/daily` and `media/daily`
  from the last 26 hours, and a clean `/var/log/terracore-backup.log`.
- [ ] **A restore was tested.** No restore has ever been verified on this server.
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

  The count must match the tenants in production. Record the date of the test here.
- [ ] The media backup (`ops/backup-media.sh`) produced a tar and it lists correctly
  (`tar tzf`).
- [ ] Offsite copy: decided (§ 2) and, if on, `BACKUP_OFFSITE_ENABLED=true` with a
  working rclone remote. It fails loudly when misconfigured, so test it once.
- `deploy.sh` also dumps the database before every migration; that dump is in
  addition to the nightly one.

## 6. Deploy path

- [ ] `deploy` and `gh-runner` are logged in to GHCR (done 2026-09-30). Both can
  pull the private packages.
- [x] `gh-runner` permissions match DEPLOYMENT.md § Runner permissions (verified
  2026-09-30). The first front dispatch to production without the old extra ACL
  entries is still untested.
- [ ] `FRONT_IMAGE_TAG` in the production `.env` is a real GHCR digest of
  `terracore-front`. The 2026-09-30 audit found an image ID of the local image, which
  does not resolve in GHCR and would make the first pull fail. The digest comes from
  the last green `CD Production` of `terracore-front`, applied by the front dispatch
  or by hand (`Deploy on Front Image Update`, `workflow_dispatch`, environment
  `main`). `docker manifest inspect ghcr.io/lumina-w/terracore-front@<digest>` must
  answer as `deploy`.
- [ ] `BACK_IMAGE_TAG` is not in the production `.env` yet; the first deploy writes
  it. Every other key of `backend/.env.example` is present, with no empty value that
  matters.
- [ ] The production `.env` has its own `SECRET_KEY` and `DB_PASSWORD`, different
  from staging.
- [ ] No other CD Production or front dispatch run is in progress on the day.
- [ ] Rollback rehearsed on staging: deploy a new digest, then
  `bash deploy-stg.sh sha256:<previous digest>`. It needs two images, so it can only
  be done after the second staging deploy.
- Merge order on the day, to avoid a front dispatch finding a half-moved stack:
  back first, then front, then the runbook steps. A front dispatch that arrives
  before the move records the new front digest in `.env` and may fail at
  `up -d` because the new compose requires `BACK_IMAGE_TAG`; that failure leaves
  the running legacy stack untouched, but do not rely on it, move in one sitting.

## 7. TLS, nginx and Cloudflare

- [ ] `/opt/terracore/acme` exists and belongs to `deploy` before the stack starts
  (Docker would create it as root).
- [ ] After the move, the `app.terracoreapp.co` certificate is switched to the
  webroot method and `certbot renew --dry-run` passes (DEPLOYMENT.md § SSL
  renewal). The certificate expires on 2026-12-14 and certbot starts renewing 30
  days before; a standalone renewal fails while any nginx holds port 80, and the
  production nginx always does.
- [ ] The production nginx becomes TerraCore-only. Confirm from the inventory that no
  other project depends on it (names in `server_name`, shared config).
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
- The vaccine `supply_used` finding (the field accepts deleted supplies).
- The recreate-or-reload comparison of nginx in the deploy scripts (an image ID against
  `compose images -q`) may always report "changed". The next staging deploy log
  settles it: if it says `nginx image changed` with no nginx change, it is a bug.

Details and file references: `open-findings-2026-09-30.md` in `terracore-docs`.

## 9. The day (sequence, not for now)

1. The founder confirms in writing and the window starts.
2. Fresh backup (`./ops/backup-all.sh`) and the tenant and user counts.
3. Merge `stg -> main` in `terracore-back` by hand. Wait for `CD Production`: `test`
   and `image` green, `deploy` stopped at the project guard.
4. Merge `stg -> main` in `terracore-front` by hand. Its `CD Production` publishes
   `main-<sha>` and dispatches the digest.
5. Run DEPLOYMENT.md § Moving production to the isolated stack, steps 1 to 6.
6. Switch certbot to webroot (§ SSL renewal).
7. Verify: health through `https://terracoreapp.co/api/v1/health/`, sign-in on
   `https://app.terracoreapp.co`, Celery queues, a manual backup, the counts from
   step 2.
8. Keep the old volumes for several days; remove them later, with an explicit
   decision.

Rollback while the old volumes are untouched: DEPLOYMENT.md § Moving production to
the isolated stack, last paragraph.
