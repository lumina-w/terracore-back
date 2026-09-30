#!/bin/bash
set -e

REPO="${TERRACORE_STG_REPO_PATH:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
BACKEND="$REPO/backend"
COMPOSE="$BACKEND/docker-compose.stg.yml"
ENV_FILE="$BACKEND/.env.stg"
# docker-compose.stg.yml interpolates ${DB_*} and ${FRONT_IMAGE_TAG_STG} in the
# YAML itself. Compose only reads backend/.env for that unless told otherwise;
# env_file: .env.stg feeds the containers, not the interpolation.
DC=(docker compose --env-file "$ENV_FILE" -f "$COMPOSE")

# Health check target. nginx.stg.conf publishes on 127.0.0.1:2053, not the
# standard 443 prod uses, so both container and port differ from deploy.sh.
HEALTH_HOST="stg.terracoreapp.co"
HEALTH_PATH="/api/v1/health/"
HEALTH_PORT=2053
HEALTH_RETRIES=30
HEALTH_INTERVAL=5

# --first-deploy forces the empty-VPS path below. Without it, the same path
# is still used automatically when terracore-stg-web doesn't exist yet.
FIRST_DEPLOY=0
for arg in "$@"; do
  case "$arg" in
    --first-deploy) FIRST_DEPLOY=1 ;;
  esac
done
if [ "$FIRST_DEPLOY" = "0" ] && ! docker inspect terracore-stg-web >/dev/null 2>&1; then
  echo "      no terracore-stg-web container found, treating this as a first deploy"
  FIRST_DEPLOY=1
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "❌ $ENV_FILE not found. Create it from backend/.env.stg.example." >&2
  exit 1
fi
if ! grep -qE '^FRONT_IMAGE_TAG_STG=.+' "$ENV_FILE"; then
  echo "❌ FRONT_IMAGE_TAG_STG is empty in $ENV_FILE. Set it to the front image" >&2
  echo "   digest (sha256:...) or trigger a stg front-image-updated dispatch." >&2
  exit 1
fi

cd "$REPO"

echo "🚀 TerraCore Deploy from GitHub (staging)"

echo "[1/4] Pulling backend..."
git fetch origin stg
git reset --hard origin/stg

if [ "$FIRST_DEPLOY" = "1" ]; then
  echo "[2/4] First deploy: pulling and building every image..."
  "${DC[@]}" pull db redis front
  "${DC[@]}" build web scheduler celery celery-beat nginx

  echo "[3/4] Bringing up the full stack..."
  "${DC[@]}" up -d

  echo "      waiting for web to report healthy..."
  attempt=1
  while [ "$attempt" -le "$HEALTH_RETRIES" ]; do
    status="$(docker inspect --format '{{.State.Health.Status}}' terracore-stg-web 2>/dev/null || true)"
    [ "$status" = "healthy" ] && break
    attempt=$((attempt + 1))
    sleep "$HEALTH_INTERVAL"
  done
  if [ "$status" != "healthy" ]; then
    echo "❌ web never became healthy after $((HEALTH_RETRIES * HEALTH_INTERVAL))s." >&2
    exit 1
  fi

  echo "[4/4] Running migrations..."
  "${DC[@]}" exec -T web python manage.py migrate --no-input

else
  # Staging has no pre-migration backup step: unlike deploy.sh, ops/backup-pg.sh
  # is hardcoded to the production DB container and .env, so it can't back up
  # the stg database. Staging data is disposable by design.
  # scheduler, celery and celery-beat build from the same Dockerfile.prod as web
  # but get their own images, so they are rebuilt and recreated too. Otherwise
  # they keep the code and the worker command (-Q) of the first deploy.
  echo "[2/4] Building images (old stack still serving)..."
  "${DC[@]}" build web nginx scheduler celery celery-beat

  echo "[3/4] Restarting containers and migrating..."
  "${DC[@]}" up -d --no-deps db
  sleep 10
  "${DC[@]}" run --rm web python manage.py migrate --no-input

  PREV_NGINX_IMAGE="$(docker inspect --format '{{.Image}}' terracore-stg-nginx 2>/dev/null || true)"
  NEW_NGINX_IMAGE="$("${DC[@]}" images -q nginx 2>/dev/null || true)"

  "${DC[@]}" up -d --no-deps --build web scheduler celery celery-beat

  if [ -z "$PREV_NGINX_IMAGE" ] || [ "$PREV_NGINX_IMAGE" != "$NEW_NGINX_IMAGE" ]; then
    echo "      nginx image changed, restarting nginx too"
    "${DC[@]}" up -d --no-deps --build nginx
  else
    # A running nginx resolves web once, when it loads its config. web was just
    # recreated (new address possible), so reload nginx to resolve it again.
    echo "      nginx image unchanged, reloading it to resolve web again"
    "${DC[@]}" exec -T nginx sh -c 'nginx -t && nginx -s reload'
  fi

  echo "[4/4] Restart complete."
fi

echo "Waiting for the service to answer..."
attempt=1
while [ "$attempt" -le "$HEALTH_RETRIES" ]; do
  if curl -fsS -k --max-time 5 \
       -H "Host: $HEALTH_HOST" \
       "https://127.0.0.1:$HEALTH_PORT$HEALTH_PATH" >/dev/null 2>&1; then
    echo "✅ Deploy complete — health check passed after ${attempt} attempt(s)."
    exit 0
  fi
  attempt=$((attempt + 1))
  sleep "$HEALTH_INTERVAL"
done

echo "" >&2
echo "❌ Deploy FAILED: no healthy response after $((HEALTH_RETRIES * HEALTH_INTERVAL))s." >&2
echo "" >&2
echo "   Logs: docker compose --env-file $ENV_FILE -f $COMPOSE logs --tail=50 web" >&2
echo "" >&2
exit 1
