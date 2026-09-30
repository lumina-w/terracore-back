#!/usr/bin/env bash
# restore-pg.sh — Restore a backup into the running terracore-db container
#
# Usage:
#   ./ops/restore-pg.sh /opt/backups/terracore/postgres/daily/terracore_20260503_020000.sql.gz
#
# WARNING: drops all existing data in DB_NAME before restoring.

set -euo pipefail

BACKUP_FILE="${1:-}"
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$REPO_DIR/backend/.env"
DB_CONTAINER="terracore-db"

if [[ -z "$BACKUP_FILE" ]]; then
  echo "Usage: $0 <backup_file.sql.gz>" >&2
  exit 1
fi

if [[ ! -f "$BACKUP_FILE" ]]; then
  echo "ERROR: file not found: $BACKUP_FILE" >&2
  exit 1
fi

# Same guard as backup-pg.sh. Without it, a missing .env makes `source` abort
# under `set -euo pipefail` with a cryptic message — during a restore, i.e. an
# emergency, which is the worst moment for an unclear failure.
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: .env not found at $ENV_FILE" >&2
  exit 1
fi
set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

echo ""
echo "  Backup : $BACKUP_FILE"
echo "  Target : $DB_NAME on container $DB_CONTAINER"
echo ""
echo "  WARNING: this will DROP and recreate all data in $DB_NAME."
echo ""
read -r -p "  Type 'yes' to continue: " confirm
[[ "$confirm" == "yes" ]] || { echo "Aborted."; exit 1; }

# Drop and recreate the database
docker exec "$DB_CONTAINER" \
  psql -U "$DB_USER" -d postgres \
  -c "DROP DATABASE IF EXISTS \"$DB_NAME\";" \
  -c "CREATE DATABASE \"$DB_NAME\" OWNER \"$DB_USER\";"

# Restore
gunzip -c "$BACKUP_FILE" \
  | docker exec -i "$DB_CONTAINER" psql -U "$DB_USER" "$DB_NAME"

echo ""
echo "Restore complete."
