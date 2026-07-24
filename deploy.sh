#!/bin/bash
set -e

REPO=/home/terracore
BACKEND="$REPO/backend"
FRONTEND="$REPO/frontend"
COMPOSE="$BACKEND/docker-compose.prod.yml"

# Health check target. Goes through nginx on loopback so SSL and the reverse
# proxy are exercised without depending on external DNS.
HEALTH_HOST="terracoreapp.co"
HEALTH_PATH="/api/v1/health/"
HEALTH_RETRIES=30
HEALTH_INTERVAL=5

cd "$REPO"

echo "🚀 TerraCore Deploy from GitHub"

echo "[1/7] Pulling backend..."
git fetch origin main
git reset --hard origin/main

echo "[2/7] Updating frontend submodule..."
git submodule sync
git submodule foreach git fetch origin
git submodule foreach git reset --hard origin/main
cd "$FRONTEND"
git fetch origin
git reset --hard origin/main
cd "$REPO"

echo "[3/7] Building frontend..."
cd "$FRONTEND"
npm ci --silent
NODE_OPTIONS="--max-old-space-size=1024" npm run build
cd "$REPO"

# Tag the image currently serving traffic before the build overwrites it, so a
# rollback is `docker tag terracore-web:previous <current> && up -d` instead of
# reverting the commit and re-running this whole script.
echo "[4/7] Tagging current image for rollback..."
PREV_IMAGE="$(docker inspect --format '{{.Image}}' terracore-web 2>/dev/null || true)"
if [ -n "$PREV_IMAGE" ]; then
  docker tag "$PREV_IMAGE" terracore-web:previous
  echo "      terracore-web:previous -> $PREV_IMAGE"
else
  echo "      no running terracore-web container; nothing to tag (first deploy?)"
fi

# Build while the old stack is still serving traffic. A failure here aborts the
# deploy via set -e with production untouched.
echo "[5/7] Building images (old stack still serving)..."
docker-compose -f "$COMPOSE" build web nginx

# Migrations are destructive and irreversible. Take a dump first, while the
# current db container is still up. Set SKIP_PRE_MIGRATION_BACKUP=1 to bypass
# this in an emergency; it is deliberately fatal otherwise.
echo "[6/7] Backing up database before migrating..."
if [ "${SKIP_PRE_MIGRATION_BACKUP:-0}" = "1" ]; then
  echo "      SKIPPED (SKIP_PRE_MIGRATION_BACKUP=1)"
else
  bash "$REPO/ops/backup-pg.sh"
fi

echo "[7/7] Restarting containers..."
docker-compose -f "$COMPOSE" down --remove-orphans || true
docker rm -f terracore-db terracore-web terracore-nginx terracore-celery terracore-celery-beat terracore-redis 2>/dev/null || true
docker network rm backend_default 2>/dev/null || true
docker-compose -f "$COMPOSE" up -d db
sleep 10
docker-compose -f "$COMPOSE" run --rm web python manage.py migrate --no-input
docker-compose -f "$COMPOSE" up -d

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
echo "   Logs:     docker-compose -f $COMPOSE logs --tail=50 web" >&2
echo "   Rollback: docker tag terracore-web:previous \$(docker-compose -f $COMPOSE images -q web)" >&2
echo "             docker-compose -f $COMPOSE up -d web" >&2
echo "" >&2
exit 1
