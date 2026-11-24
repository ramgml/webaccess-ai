#!/usr/bin/env bash
# Swap the restored rollback database into the working database on code-factory.
#
# This is the only supported way to replace the source working database during
# a reverse rollback. It is fail-closed:
#   * the postgres container must be running, both databases must exist and a
#     stale safety copy must not exist;
#   * non-idle sessions abort the swap; only plain `idle` sessions are
#     terminated and then re-checked;
#   * the working database is renamed to gateway_pre_rollback, then the
#     restored database is renamed to the working name;
#   * if the second rename fails, gateway_pre_rollback is renamed back
#     immediately and the script exits non-zero;
#   * the script never starts the gateway, Crawl4AI or timers. The operator
#     starts them only after the separate source health check in 6.3.
#
# Usage (host: code-factory):
#   WAI_ROOT=/srv/webaccess-ai bash /root/webaccess-rollback/swap_source_db.sh
#
# Environment:
#   WAI_ROOT      /srv/webaccess-ai
#   RESTORED_DB   webaccess_rollback
#   PREVIOUS_DB   gateway_pre_rollback
#   EXPECTED_ALEMBIC 0005

set -euo pipefail

ROOT="${WAI_ROOT:-/srv/webaccess-ai}"
RESTORED_DB="${RESTORED_DB:-webaccess_rollback}"
PREVIOUS_DB="${PREVIOUS_DB:-gateway_pre_rollback}"
EXPECTED_ALEMBIC="${EXPECTED_ALEMBIC:-0005}"
COMPOSE=(docker compose --project-directory "$ROOT" -f "$ROOT/docker-compose.yml")

die() {
	echo "FAIL: $*" >&2
	exit 1
}

log() {
	printf '%s\n' "$*"
}

require_identifier() {
	local name="$1"
	[[ "$name" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] ||
		die "invalid database identifier: $name"
	case "$name" in
	postgres | template0 | template1)
		die "refusing to touch system database: $name"
		;;
	esac
}

psql_db() {
	local db="$1" sql="$2"
	"${COMPOSE[@]}" exec -T postgres sh -c \
		'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -Atc "$2"' \
		sh "$db" "$sql"
}

db_exists() {
	local name="$1"
	[[ "$(psql_db postgres "select 1 from pg_database where datname = '$name'")" == "1" ]]
}

session_counts() {
	local db="$1"
	psql_db postgres \
		"select coalesce(state, 'unknown') || '=' || count(*) from pg_stat_activity \
		 where datname = '$db' and pid <> pg_backend_pid() \
		 and backend_type = 'client backend' group by state order by 1"
}

require_scalar() {
	local db="$1" sql="$2" value
	value="$(psql_db "$db" "$sql")"
	[[ "$value" =~ ^[0-9]+$ ]] || die "unexpected scalar from $db: $value"
	[[ "$value" -gt 0 ]] || die "database $db has no user tables; restore it first"
}

[[ -d "$ROOT" ]] || die "missing source root: $ROOT"
require_identifier "$RESTORED_DB"
require_identifier "$PREVIOUS_DB"

[[ -n "$("${COMPOSE[@]}" ps -q --status running postgres)" ]] ||
	die "postgres is not running; start the data service and retry"

WORK_DB="$("${COMPOSE[@]}" exec -T postgres sh -c 'printf "%s" "$POSTGRES_DB"')"
require_identifier "$WORK_DB"
[[ "$WORK_DB" != "$RESTORED_DB" ]] ||
	die "restored database must differ from the working database ($WORK_DB)"
[[ "$WORK_DB" != "$PREVIOUS_DB" ]] ||
	die "working database must differ from the safety copy ($PREVIOUS_DB)"

db_exists "$WORK_DB" || die "working database is missing: $WORK_DB"
db_exists "$RESTORED_DB" || die "restored database is missing: $RESTORED_DB"
if db_exists "$PREVIOUS_DB"; then
	die "conflicting $PREVIOUS_DB already exists; review the previous failed swap before continuing"
fi

require_scalar "$RESTORED_DB" \
	"select count(*) from information_schema.tables where table_schema not in ('pg_catalog', 'information_schema')"
RESTORED_VERSION="$(psql_db "$RESTORED_DB" 'select version_num from alembic_version')"
[[ "$RESTORED_VERSION" == "$EXPECTED_ALEMBIC" ]] ||
	die "restored database alembic_version is '$RESTORED_VERSION', expected $EXPECTED_ALEMBIC"

SESSIONS="$(session_counts "$WORK_DB")"
if [[ -n "$SESSIONS" ]]; then
	if printf '%s\n' "$SESSIONS" | grep -vq '^idle='; then
		die "non-idle sessions in $WORK_DB: $SESSIONS; stop the writer and retry"
	fi
	log "terminating idle sessions in $WORK_DB: $SESSIONS"
	psql_db postgres \
		"select count(*) from (select pg_terminate_backend(pid) from pg_stat_activity \
		 where datname = '$WORK_DB' and pid <> pg_backend_pid() \
		 and backend_type = 'client backend' and state = 'idle') s" >/dev/null
	SESSIONS="$(session_counts "$WORK_DB")"
	[[ -z "$SESSIONS" ]] ||
		die "sessions still present in $WORK_DB after terminating idle: $SESSIONS"
fi

SESSIONS="$(session_counts "$RESTORED_DB")"
if [[ -n "$SESSIONS" ]]; then
	if printf '%s\n' "$SESSIONS" | grep -vq '^idle='; then
		die "non-idle sessions in $RESTORED_DB: $SESSIONS; disconnect them and retry"
	fi
	log "terminating idle sessions in $RESTORED_DB: $SESSIONS"
	psql_db postgres \
		"select count(*) from (select pg_terminate_backend(pid) from pg_stat_activity \
		 where datname = '$RESTORED_DB' and pid <> pg_backend_pid() \
		 and backend_type = 'client backend' and state = 'idle') s" >/dev/null
	SESSIONS="$(session_counts "$RESTORED_DB")"
	[[ -z "$SESSIONS" ]] ||
		die "sessions still present in $RESTORED_DB after terminating idle: $SESSIONS"
fi

log "renaming $WORK_DB -> $PREVIOUS_DB"
psql_db postgres "ALTER DATABASE \"$WORK_DB\" RENAME TO \"$PREVIOUS_DB\"" ||
	die "first rename failed; nothing changed; source must stay stopped"

log "renaming $RESTORED_DB -> $WORK_DB"
if ! psql_db postgres "ALTER DATABASE \"$RESTORED_DB\" RENAME TO \"$WORK_DB\""; then
	log "second rename failed; compensating $PREVIOUS_DB -> $WORK_DB"
	if psql_db postgres "ALTER DATABASE \"$PREVIOUS_DB\" RENAME TO \"$WORK_DB\""; then
		db_exists "$WORK_DB" ||
			die "compensation returned but $WORK_DB is missing; source must stay stopped"
		die "second rename failed; $PREVIOUS_DB restored to $WORK_DB; source must stay stopped"
	fi
	die "second rename failed and compensation failed; source must stay stopped; working data is in $PREVIOUS_DB"
fi

SWAPPED_VERSION="$(psql_db "$WORK_DB" 'select version_num from alembic_version')"
[[ "$SWAPPED_VERSION" == "$EXPECTED_ALEMBIC" ]] ||
	die "swapped database alembic_version is '$SWAPPED_VERSION', expected $EXPECTED_ALEMBIC"
db_exists "$PREVIOUS_DB" || die "safety copy $PREVIOUS_DB is missing after the swap"
"${COMPOSE[@]}" exec -T postgres sh -c \
	'exec pg_isready -U "$POSTGRES_USER" -d "$1"' sh "$WORK_DB" >/dev/null ||
	die "pg_isready failed for $WORK_DB after the swap"

log "swapped: $WORK_DB is now the restored database; safety copy: $PREVIOUS_DB"
log "source gateway, Crawl4AI and timers stay stopped; run the source health check in 6.3 before starting them"
