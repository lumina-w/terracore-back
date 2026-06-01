#!/bin/bash
set -e

echo "🚀 TerraCore Deploy from GitHub"
cd /home/terracore/backend

echo "[1/5] Pulling backend..."
git fetch origin main
git reset --hard origin/main

echo "[2/5] Updating frontend submodule..."
git submodule sync
git submodule foreach git fetch origin
git submodule foreach git reset --hard origin/main
cd frontend
git fetch origin
git reset --hard origin/main
cd ..
git add frontend

echo "[3/5] Building frontend..."
cd frontend
npm ci --silent
NODE_OPTIONS="--max-old-space-size=1024" npm run build
cd ..

echo "[4/5] Restarting containers..."
docker-compose -f docker-compose.prod.yml down --remove-orphans || true
docker rm -f terracore-db terracore-web terracore-nginx terracore-celery terracore-celery-beat terracore-redis 2>/dev/null || true
docker network rm backend_default 2>/dev/null || true
docker-compose -f docker-compose.prod.yml build web nginx
docker-compose -f docker-compose.prod.yml up -d db
sleep 10
docker-compose -f docker-compose.prod.yml run --rm web python manage.py migrate --no-input
docker-compose -f docker-compose.prod.yml up -d

echo "✅ Deploy complete."
