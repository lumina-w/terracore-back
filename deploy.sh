#!/bin/bash
set -e

REPO="${TERRACORE_REPO_PATH:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
BACKEND="$REPO/backend"
COMPOSE="$BACKEND/docker-compose.prod.yml"

# Health check target. Goes through nginx on loopback so SSL and the reverse
# proxy are exercised without depending on external DNS.
HEALTH_HOST="terracoreapp.co"
HEALTH_PATH="/api/v1/health/"
HEALTH_RETRIES=30
HEALTH_INTERVAL=5

# --first-deploy forces the empty-VPS path below. Without it, the same path
# is still used automatically when terracore-web doesn't exist yet, so a
# forgotten flag on a genuinely empty box doesn't fall through to the
# redeploy path and silently skip redis/celery/celery-beat/scheduler/front.
FIRST_DEPLOY=0
for arg in "$@"; do
  case "$arg" in
    --first-deploy) FIRST_DEPLOY=1 ;;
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

cd "$REPO"

echo "🚀 TerraCore Deploy from GitHub"

echo "[1/5] Pulling backend..."
git fetch origin main
git reset --hard origin/main

if [ "$FIRST_DEPLOY" = "1" ]; then
  echo "[2/5] First deploy: pulling and building every image..."
  docker compose -f "$COMPOSE" pull db redis front
  docker compose -f "$COMPOSE" build web scheduler celery celery-beat nginx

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
  # Tag the image currently serving traffic before the build overwrites it, so
  # a rollback is `docker tag <web image>:previous <web image>:latest && up -d`
  # instead of reverting the commit and re-running this whole script.
  # web has no `image:` in the compose file, so compose names it <project>-web
  # (terracore-prod-web today); reading it off the running container keeps the tag on
  # the name compose actually runs. The source is the running image ID, not
  # :latest, which may already point at a build that was never deployed.
  echo "[2/5] Tagging current image for rollback..."
  WEB_IMAGE="$(docker inspect --format '{{.Config.Image}}' terracore-web)"
  PREV_IMAGE="$(docker inspect --format '{{.Image}}' terracore-web)"
  docker tag "$PREV_IMAGE" "$WEB_IMAGE:previous"
  echo "      $WEB_IMAGE:previous -> $PREV_IMAGE"

  # Build while the old stack is still serving traffic. A failure here aborts
  # the deploy via set -e with production untouched. scheduler/celery/celery-beat
  # build from the same Dockerfile.prod as web (see docker-compose.prod.yml) but
  # get their own images, so they must be rebuilt too or they keep running stale
  # code after a deploy.
  echo "[3/5] Building images (old stack still serving)..."
  docker compose -f "$COMPOSE" build web nginx scheduler celery celery-beat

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

  # Targeted restart: web plus the Celery workers and the scheduler come down so
  # they pick up the freshly built image and the current .env; nginx only when
  # its image actually changed. db, redis and front keep running untouched.
  # Recreating celery/celery-beat/scheduler interrupts any in-flight task, but
  # queued work stays in Redis and is redelivered on restart, and this is the
  # only way these containers stop running a stale image/.env after a deploy
  # (`docker restart` would not reload the env file).
  PREV_NGINX_IMAGE="$(docker inspect --format '{{.Image}}' terracore-nginx 2>/dev/null || true)"
  NEW_NGINX_IMAGE="$(docker compose -f "$COMPOSE" images -q nginx 2>/dev/null || true)"

  docker compose -f "$COMPOSE" up -d --no-deps --build web scheduler celery celery-beat

  if [ -z "$PREV_NGINX_IMAGE" ] || [ "$PREV_NGINX_IMAGE" != "$NEW_NGINX_IMAGE" ]; then
    echo "      nginx image changed, restarting nginx too"
    docker compose -f "$COMPOSE" up -d --no-deps --build nginx
  else
    # A running nginx resolves web once, when it loads its config. web was just
    # recreated (new address possible), so reload nginx to resolve it again.
    echo "      nginx image unchanged, reloading it to resolve web again"
    docker compose -f "$COMPOSE" exec -T nginx sh -c 'nginx -t && nginx -s reload'
  fi
fi

echo "Waiting for the service to answer..."
attempt=1
while [ "$attempt" -le "$HEALTH_RETRIES" ]; do
  if curl -fsS -k --max-time 5 \
       -H "Host: $HEALTH_HOST" \
       "https://127.0.0.1$HEALTH_PATH" >/dev/null 2>&1; then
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
if [ -n "${WEB_IMAGE:-}" ]; then
  echo "   Rollback: docker tag $WEB_IMAGE:previous $WEB_IMAGE:latest" >&2
  echo "             docker compose -f $COMPOSE up -d --no-deps web" >&2
fi
echo "" >&2
exit 1
