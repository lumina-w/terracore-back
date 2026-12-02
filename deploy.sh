#!/bin/bash
set -e

REPO="${TERRACORE_REPO_PATH:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
BACKEND="$REPO/backend"
COMPOSE="$BACKEND/docker-compose.prod.yml"
ENV_FILE="$BACKEND/.env"

# Health check target. Checked inside the nginx container on its plain :80,
# so the reverse proxy is exercised without depending on the shared edge
# (which owns 80/443 and may be down or not yet up during a cutover) or on
# external DNS. The Host must be the server_name: any other host gets the
# edge's catch-all.
HEALTH_HOST="app.terracoreapp.co"
HEALTH_PATH="/api/v1/health/"
HEALTH_RETRIES=30
HEALTH_INTERVAL=5

# Usage: bash deploy.sh [--first-deploy] [sha256:<digest>]
#
# The application image (web, scheduler, celery, celery-beat) is built by CD
# Production, pushed to GHCR and deployed by digest: this script pulls it, it never
# builds it. The digest comes from the argument (CD passes the one it just pushed, a
# rollback passes an older one) or, without an argument, from BACK_IMAGE_TAG in .env,
# which redeploys the image that is already recorded there. DEPLOY_SHA (40 hex, set by
# CD) pins the checkout to the commit the image was built from instead of origin/main.
#
# --first-deploy forces the empty-VPS path below. Without it, the same path
# is still used automatically when terracore-web doesn't exist yet, so a
# forgotten flag on a genuinely empty box doesn't fall through to the
# redeploy path and silently skip redis/celery/celery-beat/scheduler/front.
FIRST_DEPLOY=0
BACK_DIGEST=""
for arg in "$@"; do
  case "$arg" in
    --first-deploy) FIRST_DEPLOY=1 ;;
    sha256:*) BACK_DIGEST="$arg" ;;
    *)
      echo "❌ Unknown argument '$arg'. Usage: bash deploy.sh [--first-deploy] [sha256:<digest>]" >&2
      exit 1
      ;;
  esac
done
if [ "$FIRST_DEPLOY" = "0" ] && ! docker inspect terracore-web >/dev/null 2>&1; then
  echo "      no terracore-web container found, treating this as a first deploy"
  FIRST_DEPLOY=1
fi

# The production stack used to run in the generic compose project "backend" and
# now runs in "terracore-prod". Deploying over the old one would try to create
# containers whose names are taken, so stop before touching anything.
STACK_PROJECT="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' terracore-web 2>/dev/null || true)"
if [ -n "$STACK_PROJECT" ] && [ "$STACK_PROJECT" != "terracore-prod" ]; then
  echo "❌ terracore-web belongs to the compose project '$STACK_PROJECT', not 'terracore-prod'." >&2
  echo "   Do the one-time move first: docs/DEPLOYMENT.md § Moving production to the" >&2
  echo "   isolated stack. Nothing was changed." >&2
  exit 1
fi

# set_env_var FILE NAME VALUE: set NAME=VALUE in FILE without replacing the file, so it
# keeps its inode, owner, mode and ACL (the front image deploy runs as another user and
# relies on that ACL). The line is added when it is missing.
set_env_var() {
  local file="$1" name="$2" value="$3" tmp
  tmp="$(mktemp)"
  if grep -q "^${name}=" "$file"; then
    sed "s|^${name}=.*|${name}=${value}|" "$file" > "$tmp"
  else
    cat "$file" > "$tmp"
    [ -z "$(tail -c1 "$file")" ] || printf '\n' >> "$tmp"
    printf '%s=%s\n' "$name" "$value" >> "$tmp"
  fi
  if [ ! -s "$tmp" ]; then
    rm -f "$tmp"
    echo "❌ refusing to overwrite $file with an empty file" >&2
    return 1
  fi
  cat "$tmp" > "$file"
  rm -f "$tmp"
  if ! grep -qxF "${name}=${value}" "$file"; then
    echo "❌ ${name} was not updated in ${file}" >&2
    return 1
  fi
}

if [ ! -f "$ENV_FILE" ]; then
  echo "❌ $ENV_FILE not found. Create it from backend/.env.example." >&2
  exit 1
fi

# The digest recorded in .env is the image serving traffic now: it is the rollback target.
PREV_DIGEST="$(grep -E '^BACK_IMAGE_TAG=' "$ENV_FILE" | tail -n1 | cut -d= -f2- || true)"
BACK_DIGEST="${BACK_DIGEST:-$PREV_DIGEST}"
if ! [[ "$BACK_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]] || [[ "$BACK_DIGEST" =~ ^sha256:0{64}$ ]]; then
  echo "❌ No usable image digest. Pass sha256:<64 hex> as an argument, or set" >&2
  echo "   BACK_IMAGE_TAG in $ENV_FILE. Nothing was changed." >&2
  exit 1
fi
if [ -n "${DEPLOY_SHA:-}" ] && ! [[ "$DEPLOY_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "❌ DEPLOY_SHA must be a full 40 hex commit sha. Nothing was changed." >&2
  exit 1
fi

# A variable in the environment wins over .env for compose interpolation, so every
# compose call below uses this digest even though .env only records it once the
# migration has succeeded (see "Restarting containers").
export BACK_IMAGE_TAG="$BACK_DIGEST"

cd "$REPO"

echo "🚀 TerraCore Deploy from GitHub"
echo "      image: ghcr.io/lumina-w/terracore-back@$BACK_DIGEST"

echo "[1/5] Pulling backend..."
git fetch origin main
git reset --hard "${DEPLOY_SHA:-origin/main}"

# nginx joins terracore-edge, an external network root creates once with a
# fixed subnet (docs/DEPLOYMENT.md § Shared edge). Fail here, with production
# untouched, rather than in the middle of `up`.
if ! docker network inspect terracore-edge >/dev/null 2>&1; then
  echo "❌ Docker network terracore-edge does not exist (see docs/DEPLOYMENT.md § Shared edge)." >&2
  exit 1
fi

if [ "$FIRST_DEPLOY" = "1" ]; then
  echo "[2/5] First deploy: pulling every image..."
  docker compose -f "$COMPOSE" pull db redis front web scheduler celery celery-beat nginx
  set_env_var "$ENV_FILE" BACK_IMAGE_TAG "$BACK_DIGEST"

  echo "[3/5] First deploy has nothing to back up yet, skipping."

  echo "[4/5] Bringing up the full stack..."
  docker compose -f "$COMPOSE" up -d

  echo "      waiting for web to report healthy..."
  attempt=1
  while [ "$attempt" -le "$HEALTH_RETRIES" ]; do
    status="$(docker inspect --format '{{.State.Health.Status}}' terracore-web 2>/dev/null || true)"
    [ "$status" = "healthy" ] && break
    attempt=$((attempt + 1))
    sleep "$HEALTH_INTERVAL"
  done
  if [ "$status" != "healthy" ]; then
    echo "❌ web never became healthy after $((HEALTH_RETRIES * HEALTH_INTERVAL))s." >&2
    exit 1
  fi

  echo "[5/5] Running migrations..."
  docker compose -f "$COMPOSE" exec -T web python manage.py migrate --no-input

else
  # The image serving traffic is recorded by digest in .env (PREV_DIGEST), so there is
  # nothing to tag: a rollback is `bash deploy.sh <previous digest>`. The first deploy
  # after the move to registry images has no digest recorded yet, because the image
  # running now was built on this host.
  echo "[2/5] Image to deploy..."
  if [ -n "$PREV_DIGEST" ]; then
    echo "      serving now:  $PREV_DIGEST"
  else
    echo "      serving now:  built on this host, no digest recorded (nothing to roll back to)"
  fi
  echo "      deploying:    $BACK_DIGEST"

  # Pull while the old stack is still serving traffic. A failure here (no network,
  # not logged in to GHCR as this user, a digest that does not exist) aborts the
  # deploy via set -e with production untouched. web, scheduler, celery and
  # celery-beat run the same image (see docker-compose.prod.yml). nginx is the
  # official image pinned by digest; nothing is built on this host.
  echo "[3/5] Pulling the image (old stack still serving)..."
  docker compose -f "$COMPOSE" pull web scheduler celery celery-beat nginx

  # Migrations are destructive and irreversible. Take a dump first, while the
  # current db container is still up. Set SKIP_PRE_MIGRATION_BACKUP=1 to
  # bypass this in an emergency; it is deliberately fatal otherwise.
  echo "[4/5] Backing up database before migrating..."
  if [ "${SKIP_PRE_MIGRATION_BACKUP:-0}" = "1" ]; then
    echo "      SKIPPED (SKIP_PRE_MIGRATION_BACKUP=1)"
  else
    bash "$REPO/ops/backup-pg.sh"
  fi

  echo "[5/5] Restarting containers..."
  docker compose -f "$COMPOSE" up -d --no-deps db
  sleep 10
  docker compose -f "$COMPOSE" run --rm web python manage.py migrate --no-input

  # Record the digest only now that the migration went through, and before the app
  # is recreated: if anything above fails, .env still names the image that is
  # serving traffic, so a front image deploy that runs `up -d` meanwhile cannot
  # recreate the app on an image whose migration did not run.
  set_env_var "$ENV_FILE" BACK_IMAGE_TAG "$BACK_DIGEST"

  # Targeted restart: web plus the Celery workers and the scheduler come down so
  # they pick up the pulled image and the current .env; nginx only when
  # its definition changed. db, redis and front keep running untouched.
  # Recreating celery/celery-beat/scheduler interrupts any in-flight task, but
  # queued work stays in Redis and is redelivered on restart, and this is the
  # only way these containers stop running a stale image/.env after a deploy
  # (`docker restart` would not reload the env file).
  docker compose -f "$COMPOSE" up -d --no-deps web scheduler celery celery-beat

  # `up -d` recreates nginx only when its definition changed (image digest,
  # ports, mounts, networks) and leaves it running otherwise. The old check
  # compared the running image with `compose images`, which reports that same
  # container, so a change of ports or mounts was never applied. Then reload
  # in every case: a running nginx resolves web once, when it loads its
  # config, and web was just recreated (new address possible). The config is
  # mounted as a directory, so the reload also picks up the checked-out one.
  docker compose -f "$COMPOSE" up -d --no-deps nginx
  docker compose -f "$COMPOSE" exec -T nginx sh -c 'nginx -t && nginx -s reload'
fi

echo "Waiting for the service to answer..."
attempt=1
while [ "$attempt" -le "$HEALTH_RETRIES" ]; do
  if docker compose -f "$COMPOSE" exec -T nginx \
       wget -q -T 5 -O /dev/null --header "Host: $HEALTH_HOST" \
       "http://127.0.0.1$HEALTH_PATH" >/dev/null 2>&1; then
    echo "✅ Deploy complete — health check passed after ${attempt} attempt(s)."
    exit 0
  fi
  attempt=$((attempt + 1))
  sleep "$HEALTH_INTERVAL"
done

echo "" >&2
echo "❌ Deploy FAILED: no healthy response after $((HEALTH_RETRIES * HEALTH_INTERVAL))s." >&2
echo "" >&2
echo "   Logs:     docker compose -f $COMPOSE logs --tail=50 web" >&2
if [ -n "$PREV_DIGEST" ] && [ "$PREV_DIGEST" != "$BACK_DIGEST" ]; then
  echo "   Rollback: cd $REPO && bash deploy.sh $PREV_DIGEST" >&2
fi
echo "" >&2
exit 1
