#!/usr/bin/env bash
# backup-media.sh — Docker media volume backup via tar + gzip
#
# Mirrors backup-pg.sh: same destination layout, same retention (7 daily,
# 4 weekly), same atomic .tmp-then-move write.
#
# Backs up the volume holding user uploads (avatars, accounts/models.py).
# pg_dump does not cover it, so a database-only restore would leave every
# ImageField pointing at a file that no longer exists.
#
# Not run directly by cron — ops/backup-all.sh is the entry point.

set -euo pipefail

# ── Config ─────────────────────────────────────────────────────────────────────
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$REPO_DIR/backend/.env"
BACKUP_DIR="/opt/backups/media"
RETAIN_DAILY=7    # days
RETAIN_WEEKLY=28  # days (4 weeks)

# Compose prefixes volumes with the project name, which is the directory
# holding the compose file: backend/ -> backend_media_data. Corroborated by
# deploy.sh, which removes the matching network `backend_default`.
# Override in .env if the project name ever changes; `docker volume ls` confirms.
DEFAULT_MEDIA_VOLUME="backend_media_data"

# ── Load config from .env (same pattern as backup-pg.sh) ──────────────────────
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: .env not found at $ENV_FILE" >&2
  exit 1
fi
set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

MEDIA_VOLUME="${MEDIA_VOLUME:-$DEFAULT_MEDIA_VOLUME}"

# ── Preflight ─────────────────────────────────────────────────────────────────
if ! docker volume inspect "$MEDIA_VOLUME" >/dev/null 2>&1; then
  echo "ERROR: docker volume not found: $MEDIA_VOLUME" >&2
  echo "       list the real names with: docker volume ls" >&2
  echo "       then set MEDIA_VOLUME=<name> in $ENV_FILE" >&2
  exit 1
fi

# ── Paths ──────────────────────────────────────────────────────────────────────
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
DOW=$(date +%u)  # 1=Mon … 7=Sun

mkdir -p "$BACKUP_DIR/daily" "$BACKUP_DIR/weekly"

DAILY_FILE="$BACKUP_DIR/daily/media_${TIMESTAMP}.tar.gz"
TMP_FILE="${DAILY_FILE}.tmp"

# ── Archive ───────────────────────────────────────────────────────────────────
# Read-only mount through a throwaway container: no dependency on the volume
# being attached to a running service, so this works mid-deploy too.
docker run --rm -v "$MEDIA_VOLUME":/data:ro alpine:3 \
  tar czf - -C /data . > "$TMP_FILE"

# An empty media volume is legitimate (no uploads yet), so emptiness is not an
# error here — unlike the database dump. What must hold is that the archive is
# not corrupt.
if ! gzip -t "$TMP_FILE" 2>/dev/null; then
  echo "[$(date -Iseconds)] ERROR: archive is corrupt — aborting" >&2
  rm -f "$TMP_FILE"
  exit 1
fi

ENTRIES=$(tar tzf "$TMP_FILE" 2>/dev/null | grep -cv '^\./$' || true)

mv "$TMP_FILE" "$DAILY_FILE"
echo "[$(date -Iseconds)] daily: $DAILY_FILE ($(du -sh "$DAILY_FILE" | cut -f1), ${ENTRIES} entries)"

if [[ "$ENTRIES" -eq 0 ]]; then
  echo "[$(date -Iseconds)] NOTE: media volume is empty (no uploads yet)"
fi

# ── Weekly copy (Sunday only) ──────────────────────────────────────────────────
if [[ "$DOW" == "7" ]]; then
  WEEKLY_FILE="$BACKUP_DIR/weekly/media_${TIMESTAMP}.tar.gz"
  cp "$DAILY_FILE" "$WEEKLY_FILE"
  echo "[$(date -Iseconds)] weekly: $WEEKLY_FILE"
fi

# ── Retention ─────────────────────────────────────────────────────────────────
find "$BACKUP_DIR/daily"  -name "media_*.tar.gz" -mtime +"$RETAIN_DAILY"  -delete
find "$BACKUP_DIR/weekly" -name "media_*.tar.gz" -mtime +"$RETAIN_WEEKLY" -delete
