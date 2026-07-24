#!/usr/bin/env bash
# install-cron.sh — install or update the nightly backup entry in the crontab
#
# Idempotent: running it N times leaves exactly one managed entry. The absolute
# path is derived from this script's own location, so relocating the repo and
# re-running is enough to fix the path. Hand-editing the crontab is what left
# backup-pg.sh pointing at a stale path, so this exists to remove that step.
#
# Usage:
#   ./ops/install-cron.sh              install or update the entry
#   ./ops/install-cron.sh --dry-run    print the resulting crontab, change nothing
#   ./ops/install-cron.sh --remove     remove the managed entry
#
# Runs as whichever user owns it. That user needs Docker access, since the
# backup shells into the terracore-db container.

set -euo pipefail

# ── Config ─────────────────────────────────────────────────────────────────────
SCHEDULE="0 2 * * *"
LOG_FILE="/var/log/terracore-backup.log"
MARKER="# terracore-backup — managed by ops/install-cron.sh, do not edit by hand"

# Entry point the cron line invokes. Single entry on purpose: one cron line
# drives every backup (database + media) so they cannot drift out of sync.
OPS_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKUP_SCRIPT="$OPS_DIR/backup-all.sh"

# Any previously managed line is matched by this pattern rather than by an exact
# path, so an entry left behind at an old location is still replaced.
STALE_PATTERN='ops/backup-[a-z-]+\.sh'

# `crontab` is indirected so the test suite can exercise this with a stub.
CRONTAB_CMD="${CRONTAB_CMD:-crontab}"

# ── Args ───────────────────────────────────────────────────────────────────────
MODE="install"
case "${1:-}" in
  --dry-run) MODE="dry-run" ;;
  --remove)  MODE="remove" ;;
  -h|--help)
    sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
  "") ;;
  *)
    echo "ERROR: unknown option: $1 (try --help)" >&2
    exit 1
    ;;
esac

# ── Validate ───────────────────────────────────────────────────────────────────
if [[ "$MODE" != "remove" && ! -x "$BACKUP_SCRIPT" ]]; then
  echo "ERROR: backup script not found or not executable: $BACKUP_SCRIPT" >&2
  echo "       run: chmod +x $BACKUP_SCRIPT" >&2
  exit 1
fi

# ── Build the new crontab ──────────────────────────────────────────────────────
# An empty crontab makes `crontab -l` exit non-zero; that is not an error here.
current="$($CRONTAB_CMD -l 2>/dev/null || true)"

# Drop the marker and any previously managed backup line, at any path.
filtered="$(
  printf '%s' "$current" \
    | grep -vFx "$MARKER" \
    | grep -vE "$STALE_PATTERN" \
    || true
)"

CRON_LINE="$SCHEDULE $BACKUP_SCRIPT >> $LOG_FILE 2>&1"

if [[ "$MODE" == "remove" ]]; then
  new_crontab="$filtered"
else
  # Keep exactly one trailing newline between the old content and the new block.
  if [[ -n "$filtered" ]]; then
    new_crontab="$filtered"$'\n'"$MARKER"$'\n'"$CRON_LINE"
  else
    new_crontab="$MARKER"$'\n'"$CRON_LINE"
  fi
fi

# ── Apply ──────────────────────────────────────────────────────────────────────
if [[ "$MODE" == "dry-run" ]]; then
  echo "── resulting crontab (dry run, nothing applied) ──"
  printf '%s\n' "$new_crontab"
  echo "── end ──"
  exit 0
fi

printf '%s\n' "$new_crontab" | $CRONTAB_CMD -

if [[ "$MODE" == "remove" ]]; then
  echo "Removed the managed backup entry from the crontab."
else
  echo "Installed: $CRON_LINE"
  echo "Log:       $LOG_FILE"
  echo "Verify:    crontab -l"
fi
