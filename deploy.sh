#!/bin/bash
set -e

echo "TerraCore Deploy from GitHub"
echo "================================"

cd /home/terracore/backend

echo "[1/4] Pulling backend..."
git pull origin main

echo "[2/4] Updating frontend submodule..."
git submodule sync
git submodule update --init --remote

echo "[3/4] Building frontend..."
cd frontend
npm ci --silent
npm run build
cd ..

echo "[4/4] Restarting containers..."
docker-compose -f docker-compose.prod.yml down
docker-compose -f docker-compose.prod.yml up -d db
sleep 10
docker-compose -f docker-compose.prod.yml run --rm web python manage.py migrate --no-input
docker-compose -f docker-compose.prod.yml up -d

echo "Deploy complete."
echo "https://app.terracoreapp.co"
