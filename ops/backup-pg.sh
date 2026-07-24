#!/usr/bin/env bash
# backup-pg.sh — PostgreSQL backup via docker exec + gzip
#
# Daily:  keeps last 7 days
# Weekly: keeps last 4 weeks (copy taken every Sunday)
#
# Cron setup (run as root or the user that owns Docker):
#   ./ops/install-cron.sh
#
# That script derives the absolute path from its own location and is idempotent,
# so it stays correct if the repo is ever moved. Installing the line by hand is
# what left this comment pointing at a stale path for months. The equivalent is:
#   0 2 * * * /home/terracore/ops/backup-pg.sh >> /var/log/terracore-backup.log 2>&1
#
# Optional B2 offsite: install rclone, run `rclone config`, then uncomment the
# rclone block at the bottom of this script.

set -euo pipefail

# ── Config ─────────────────────────────────────────────────────────────────────
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$REPO_DIR/backend/.env"
BACKUP_DIR="/opt/backups/postgres"
DB_CONTAINER="terracore-db"
RETAIN_DAILY=7    # days
RETAIN_WEEKLY=28  # days (4 weeks)

# ── Load DB credentials from .env ─────────────────────────────────────────────
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: .env not found at $ENV_FILE" >&2
  exit 1
fi
set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

# ── Paths ──────────────────────────────────────────────────────────────────────
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
DOW=$(date +%u)  # 1=Mon … 7=Sun

mkdir -p "$BACKUP_DIR/daily" "$BACKUP_DIR/weekly"

DAILY_FILE="$BACKUP_DIR/daily/terracore_${TIMESTAMP}.sql.gz"
TMP_FILE="${DAILY_FILE}.tmp"

# ── Dump ───────────────────────────────────────────────────────────────────────
docker exec "$DB_CONTAINER" \
  pg_dump -U "$DB_USER" "$DB_NAME" \
  | gzip > "$TMP_FILE"

if [[ ! -s "$TMP_FILE" ]]; then
  echo "[$(date -Iseconds)] ERROR: dump is empty — aborting" >&2
  rm -f "$TMP_FILE"
  exit 1
fi

mv "$TMP_FILE" "$DAILY_FILE"
echo "[$(date -Iseconds)] daily: $DAILY_FILE ($(du -sh "$DAILY_FILE" | cut -f1))"

# ── Weekly copy (Sunday only) ──────────────────────────────────────────────────
if [[ "$DOW" == "7" ]]; then
  WEEKLY_FILE="$BACKUP_DIR/weekly/terracore_${TIMESTAMP}.sql.gz"
  cp "$DAILY_FILE" "$WEEKLY_FILE"
  echo "[$(date -Iseconds)] weekly: $WEEKLY_FILE"
fi

# ── Retention ─────────────────────────────────────────────────────────────────
find "$BACKUP_DIR/daily"  -name "terracore_*.sql.gz" -mtime +"$RETAIN_DAILY"  -delete
find "$BACKUP_DIR/weekly" -name "terracore_*.sql.gz" -mtime +"$RETAIN_WEEKLY" -delete

# ── Offsite: Backblaze B2 via rclone (optional) ────────────────────────────────
# Requires: apt install rclone && rclone config  (create remote named "b2")
#
# rclone copy "$BACKUP_DIR" b2:your-bucket-name/postgres/ \
#   --transfers=2 \
#   --log-level=INFO \
#   --log-file=/var/log/terracore-rclone.log
