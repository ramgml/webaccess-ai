#!/usr/bin/env bash
# Dump the target gateway database and verify the archive before publishing it.
#
# The target does not publish PostgreSQL, so pg_dump and pg_restore -l run
# inside the postgres container with the container's POSTGRES_USER/POSTGRES_DB.
# The dump is written atomically through a 0600 partial file in a 0700
# directory, then verified with pg_restore -l and SHA-256.
#
# Usage:
#   deploy/hermes/scripts/backup_postgres_target.sh
#
# Environment:
#   WAI_ROOT       /srv/webaccess-ai
#   WAI_BACKUP_DIR /var/backups/webaccess-ai-hermes
#   KEEP_DAYS      14
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/hermes/scripts/compose_common.sh
source "$SCRIPT_DIR/compose_common.sh"

BACKUP_DIR="${WAI_BACKUP_DIR:-/var/backups/webaccess-ai-hermes}"
KEEP_DAYS="${KEEP_DAYS:-14}"

umask 077
install -d -m 0700 "$BACKUP_DIR"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET="$BACKUP_DIR/gateway-$STAMP.dump"
PARTIAL="$BACKUP_DIR/.gateway-$STAMP.dump.partial"
trap 'rm -f "$PARTIAL"' EXIT

"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c '
	umask 077
	exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-privileges
' >"$PARTIAL"

test -s "$PARTIAL"
"${COMPOSE[@]}" --profile hermes exec -T postgres pg_restore -l <"$PARTIAL" >/dev/null
mv "$PARTIAL" "$TARGET"
chmod 0600 "$TARGET"
sha256sum "$TARGET" >"$TARGET.sha256"
chmod 0600 "$TARGET.sha256"

find "$BACKUP_DIR" -maxdepth 1 -name 'gateway-*.dump' -mtime +"$KEEP_DAYS" -delete
find "$BACKUP_DIR" -maxdepth 1 -name 'gateway-*.dump.sha256' -mtime +"$KEEP_DAYS" -delete

echo "backup: $TARGET ($(du -h "$TARGET" | cut -f1))"
