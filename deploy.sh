#!/bin/bash
set -e

REPO=/home/terracore
BACKEND="$REPO/backend"
FRONTEND="$REPO/frontend"
COMPOSE="$BACKEND/docker-compose.prod.yml"

cd "$REPO"

echo "🚀 TerraCore Deploy from GitHub"

echo "[1/5] Pulling backend..."
git fetch origin main
git reset --hard origin/main

echo "[2/5] Updating frontend submodule..."
git submodule sync
git submodule foreach git fetch origin
git submodule foreach git reset --hard origin/main
cd "$FRONTEND"
git fetch origin
git reset --hard origin/main
cd "$REPO"

echo "[3/5] Building frontend..."
cd "$FRONTEND"
npm ci --silent
NODE_OPTIONS="--max-old-space-size=1024" npm run build
cd "$REPO"

echo "[4/5] Restarting containers..."
docker-compose -f "$COMPOSE" down --remove-orphans || true
docker rm -f terracore-db terracore-web terracore-nginx terracore-celery terracore-celery-beat terracore-redis 2>/dev/null || true
docker network rm backend_default 2>/dev/null || true
docker-compose -f "$COMPOSE" build web nginx
docker-compose -f "$COMPOSE" up -d db
sleep 10
docker-compose -f "$COMPOSE" run --rm web python manage.py migrate --no-input
docker-compose -f "$COMPOSE" up -d

echo "✅ Deploy complete."
