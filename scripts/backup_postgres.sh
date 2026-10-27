#!/usr/bin/env bash
# Dump the gateway Postgres database into ./backups and prune old dumps.
#
# Usage:
#   ./scripts/backup_postgres.sh
#   BACKUP_DIR=/var/backups/webaccess KEEP_DAYS=30 ./scripts/backup_postgres.sh
#
# Cron example (daily at 03:00):
#   0 3 * * * cd /srv/webaccess-ai && ./scripts/backup_postgres.sh >> backups/backup.log 2>&1
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
PG_USER="${POSTGRES_USER:-gateway}"
PG_DB="${POSTGRES_DB:-gateway}"

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%d-%H%M%S)"
TARGET="$BACKUP_DIR/gateway-$STAMP.dump"

docker compose exec -T postgres pg_dump -U "$PG_USER" -d "$PG_DB" -Fc > "$TARGET"
find "$BACKUP_DIR" -name 'gateway-*.dump' -mtime +"$KEEP_DAYS" -delete

echo "backup: $TARGET ($(du -h "$TARGET" | cut -f1))"
