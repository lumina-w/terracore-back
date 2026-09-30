#!/usr/bin/env bash
# backup-all.sh — single entry point for the nightly backup
#
# This is what cron invokes (see ops/install-cron.sh). Having one entry point
# rather than one cron line per script means the database and media backups
# cannot drift out of sync: they always run together, from the same schedule.
#
# Both run even if the first fails, so a media problem never costs you the
# database dump. The exit code is non-zero if either failed.
#
# Offsite replication is wired up but OFF by default — see the block at the
# bottom and the BACKUP_OFFSITE_* entries in backend/.env.example.
#
# Usage:
#   ./ops/backup-all.sh

set -uo pipefail

OPS_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$OPS_DIR/.." && pwd)"
ENV_FILE="$REPO_DIR/backend/.env"
BACKUP_ROOT="/opt/backups/terracore"
status=0

# ── Load config from .env (same pattern as the other ops scripts) ─────────────
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$ENV_FILE"
  set +a
fi

echo "[$(date -Iseconds)] ===== TerraCore backup run starting ====="

echo "[$(date -Iseconds)] --- database ---"
if ! bash "$OPS_DIR/backup-pg.sh"; then
  echo "[$(date -Iseconds)] ERROR: database backup FAILED" >&2
  status=1
fi

echo "[$(date -Iseconds)] --- media ---"
if ! bash "$OPS_DIR/backup-media.sh"; then
  echo "[$(date -Iseconds)] ERROR: media backup FAILED" >&2
  status=1
fi

# ── Offsite replication ───────────────────────────────────────────────────────
# NOT ACTIVE until credentials exist. Everything above writes to /opt/backups/terracore,
# the same disk PostgreSQL runs on: a disk failure or a lost VPS takes the data
# and every backup of it at the same time. This block closes that gap once an
# offsite provider is configured.
#
# To activate (see docs/DEPLOYMENT.md § Offsite backups):
#   1. create a Backblaze B2 bucket (or any rclone-supported provider)
#   2. apt install rclone && rclone config   -> create a remote
#   3. set BACKUP_OFFSITE_ENABLED=true and BACKUP_RCLONE_* in backend/.env
#
# Credentials live in rclone's own config (~/.config/rclone/rclone.conf), never
# in .env and never in this repo. .env only carries non-secret routing.
BACKUP_OFFSITE_ENABLED="${BACKUP_OFFSITE_ENABLED:-false}"
BACKUP_RCLONE_REMOTE="${BACKUP_RCLONE_REMOTE:-b2}"
BACKUP_RCLONE_PATH="${BACKUP_RCLONE_PATH:-terracore-backups}"
BACKUP_RCLONE_LOG="${BACKUP_RCLONE_LOG:-/var/log/terracore-rclone.log}"

echo "[$(date -Iseconds)] --- offsite ---"
if [[ "$BACKUP_OFFSITE_ENABLED" != "true" ]]; then
  echo "[$(date -Iseconds)] SKIPPED: offsite replication is disabled."
  echo "[$(date -Iseconds)]          Backups exist only on this disk. Set"
  echo "[$(date -Iseconds)]          BACKUP_OFFSITE_ENABLED=true in $ENV_FILE to enable."
elif ! command -v rclone >/dev/null 2>&1; then
  # Enabled but unusable is a real failure, not a warning: it would otherwise
  # look like offsite is on when nothing is leaving the machine.
  echo "[$(date -Iseconds)] ERROR: offsite enabled but rclone is not installed" >&2
  echo "[$(date -Iseconds)]        apt install rclone && rclone config" >&2
  status=1
elif ! rclone listremotes 2>/dev/null | grep -qx "${BACKUP_RCLONE_REMOTE}:"; then
  echo "[$(date -Iseconds)] ERROR: rclone remote '${BACKUP_RCLONE_REMOTE}:' is not configured" >&2
  echo "[$(date -Iseconds)]        configure it with: rclone config" >&2
  echo "[$(date -Iseconds)]        available: $(rclone listremotes 2>/dev/null | tr '\n' ' ')" >&2
  status=1
else
  echo "[$(date -Iseconds)] syncing $BACKUP_ROOT -> ${BACKUP_RCLONE_REMOTE}:${BACKUP_RCLONE_PATH}"
  if rclone copy "$BACKUP_ROOT" "${BACKUP_RCLONE_REMOTE}:${BACKUP_RCLONE_PATH}" \
       --transfers=2 \
       --log-level=INFO \
       --log-file="$BACKUP_RCLONE_LOG"; then
    echo "[$(date -Iseconds)] offsite copy OK (log: $BACKUP_RCLONE_LOG)"
  else
    echo "[$(date -Iseconds)] ERROR: offsite copy FAILED (log: $BACKUP_RCLONE_LOG)" >&2
    status=1
  fi
fi

if [[ "$status" -eq 0 ]]; then
  echo "[$(date -Iseconds)] ===== backup run complete ====="
else
  echo "[$(date -Iseconds)] ===== backup run FINISHED WITH ERRORS =====" >&2
fi

exit "$status"
