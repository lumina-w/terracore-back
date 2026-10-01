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

# Health check target. The stg nginx publishes 2053:443 on every interface (Cloudflare
# reaches stg.terracoreapp.co there through an Origin Rule), not the standard 443 prod
# uses, so both container and port differ from deploy.sh. The check goes through
# loopback with the stg Host header, so it does not depend on Cloudflare or on DNS.
HEALTH_HOST="stg.terracoreapp.co"
HEALTH_PATH="/api/v1/health/"
HEALTH_PORT=2053
HEALTH_RETRIES=30
HEALTH_INTERVAL=5

# Usage: bash deploy-stg.sh [--first-deploy] [sha256:<digest>]
#
# The application image (web, scheduler, celery, celery-beat) is built by CD Staging,
# pushed to GHCR and deployed by digest: this script pulls it, it never builds it. The
# digest comes from the argument (CD passes the one it just pushed, a rollback passes an
# older one) or, without an argument, from BACK_IMAGE_TAG_STG in .env.stg, which
# redeploys the image that is already recorded there. DEPLOY_SHA (40 hex, set by CD) pins
# the checkout to the commit the image was built from instead of origin/stg.
#
# --first-deploy forces the empty-VPS path below. Without it, the same path
# is still used automatically when terracore-stg-web doesn't exist yet.
FIRST_DEPLOY=0
BACK_DIGEST=""
for arg in "$@"; do
  case "$arg" in
    --first-deploy) FIRST_DEPLOY=1 ;;
    sha256:*) BACK_DIGEST="$arg" ;;
    *)
      echo "❌ Unknown argument '$arg'. Usage: bash deploy-stg.sh [--first-deploy] [sha256:<digest>]" >&2
      exit 1
      ;;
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

# The digest recorded in .env.stg is the image serving traffic now: it is the rollback target.
PREV_DIGEST="$(grep -E '^BACK_IMAGE_TAG_STG=' "$ENV_FILE" | tail -n1 | cut -d= -f2- || true)"
BACK_DIGEST="${BACK_DIGEST:-$PREV_DIGEST}"
if ! [[ "$BACK_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]] || [[ "$BACK_DIGEST" =~ ^sha256:0{64}$ ]]; then
  echo "❌ No usable image digest. Pass sha256:<64 hex> as an argument, or set" >&2
  echo "   BACK_IMAGE_TAG_STG in $ENV_FILE. Nothing was changed." >&2
  exit 1
fi
if [ -n "${DEPLOY_SHA:-}" ] && ! [[ "$DEPLOY_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "❌ DEPLOY_SHA must be a full 40 hex commit sha. Nothing was changed." >&2
  exit 1
fi

# A variable in the environment wins over .env.stg for compose interpolation, so every
# compose call below uses this digest even though .env.stg only records it once the
# migration has succeeded (see "Restarting containers").
export BACK_IMAGE_TAG_STG="$BACK_DIGEST"

cd "$REPO"

echo "🚀 TerraCore Deploy from GitHub (staging)"
echo "      image: ghcr.io/lumina-w/terracore-back@$BACK_DIGEST"

echo "[1/4] Pulling backend..."
git fetch origin stg
git reset --hard "${DEPLOY_SHA:-origin/stg}"

if [ "$FIRST_DEPLOY" = "1" ]; then
  echo "[2/4] First deploy: pulling every image and building nginx..."
  "${DC[@]}" pull db redis front web scheduler celery celery-beat
  "${DC[@]}" build nginx
  set_env_var "$ENV_FILE" BACK_IMAGE_TAG_STG "$BACK_DIGEST"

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
  # web, scheduler, celery and celery-beat run the same image, pulled from GHCR by
  # digest, so the workers always run the code and the worker command (-Q) of the
  # image being deployed. nginx is the only image still built on this host: it only
  # copies a config file.
  echo "[2/4] Image to deploy..."
  if [ -n "$PREV_DIGEST" ]; then
    echo "      serving now:  $PREV_DIGEST"
  else
    echo "      serving now:  built on this host, no digest recorded (nothing to roll back to)"
  fi
  echo "      deploying:    $BACK_DIGEST"

  # Pull while the old stack is still serving. A failure here (no network, not logged
  # in to GHCR as this user, a digest that does not exist) aborts via set -e with the
  # stack untouched.
  echo "[3/4] Pulling the image and restarting containers..."
  "${DC[@]}" pull web scheduler celery celery-beat
  "${DC[@]}" build nginx

  "${DC[@]}" up -d --no-deps db
  sleep 10
  "${DC[@]}" run --rm web python manage.py migrate --no-input

  # Record the digest only now that the migration went through, and before the app is
  # recreated: if anything above fails, .env.stg still names the image that is serving
  # traffic, so a front image deploy that runs `up -d` meanwhile cannot recreate the
  # app on an image whose migration did not run.
  set_env_var "$ENV_FILE" BACK_IMAGE_TAG_STG "$BACK_DIGEST"

  PREV_NGINX_IMAGE="$(docker inspect --format '{{.Image}}' terracore-stg-nginx 2>/dev/null || true)"
  NEW_NGINX_IMAGE="$("${DC[@]}" images -q nginx 2>/dev/null || true)"

  "${DC[@]}" up -d --no-deps web scheduler celery celery-beat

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
if [ -n "$PREV_DIGEST" ] && [ "$PREV_DIGEST" != "$BACK_DIGEST" ]; then
  echo "   Rollback: cd $REPO && bash deploy-stg.sh $PREV_DIGEST" >&2
fi
echo "" >&2
exit 1
