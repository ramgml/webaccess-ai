#!/usr/bin/env bash
# Fail-closed gate for the ACME/TLS issuance-failure recovery (runbook 4.6).
#
# A failed issuance leaves three invariants on the target no matter where DNS
# points:
#   * `state.tls_failed` is recorded (written by `TLS_FAILURE=1 rollback`);
#   * the managed block is removed from the live Caddyfile;
#   * the target gateway is stopped.
# `maintenance` must not run in this state: it would re-add the HTTPS hostname
# and restart ACME. The recovery order depends on where DNS points:
#
#   target  DNS still points at the target (scenario B, the default). Capture
#           freeze/snapshot/dump (6.2 without maintenance) and run the reverse
#           restore 6.3 BEFORE any DNS switch; return DNS only after the source
#           is green, or with an explicit RPO_MODE=smoke-only approval.
#   source  DNS already points at the source (scenario A, or the switch already
#           happened). Never switch DNS again.
#
# The default for both states stays RPO=0 (reverse restore). Dropping the target
# database requires RPO_MODE=smoke-only and a recorded owner approval.
#
# Modes:
#   stop    stop gateway/gateway-preflight and verify the invariants (run right
#           after `TLS_FAILURE=1 rollback`, and again from 6.2)
#   target  invariants plus verified rollback dump/target snapshot; run it after
#           the dump and before 6.3/DNS
#   source  invariants plus verified inputs or the smoke-only approval; run it
#           once DNS is back on the source
#
# Usage (host: hermes-orenda):
#   deploy/hermes/recover_issuance_failure.sh stop
#   deploy/hermes/recover_issuance_failure.sh target
#   deploy/hermes/recover_issuance_failure.sh source
#
# Environment:
#   WAI_ROOT   /srv/webaccess-ai
#   STATE_DIR  /root/webaccess-migration
#   CADDYFILE  /etc/caddy/Caddyfile
#   RPO_MODE   smoke-only (only with written owner approval)

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${WAI_ROOT:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
STATE_DIR="${STATE_DIR:-/root/webaccess-migration}"
CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
TLS_FAILED="$STATE_DIR/state.tls_failed"
COMPOSE=(docker compose --project-directory "$ROOT" \
	--project-name webaccess-ai-hermes \
	-f "$ROOT/docker-compose.yml" \
	-f "$ROOT/deploy/hermes/docker-compose.hermes.yml")
BEGIN_MARK="# >>> webaccess-ai managed site >>>"
END_MARK="# <<< webaccess-ai managed site <<<"

die() {
	echo "FAIL: $*" >&2
	exit 1
}

usage() {
	echo "usage: $0 {stop|target|source}" >&2
	exit 2
}

require_file() {
	[[ -s "$1" ]] || die "missing or empty file: $1"
}

# Docker errors must never look like "nothing is running".
compose_running_services() {
	local out
	if ! out="$("${COMPOSE[@]}" ps --status running --services 2>&1)"; then
		printf '%s\n' "$out" >&2
		return 1
	fi
	printf '%s\n' "$out"
}

require_gateway_stopped() {
	local service running
	running="$(compose_running_services)" ||
		die "docker compose ps failed; cannot prove the target is stopped"
	for service in gateway gateway-preflight; do
		if printf '%s\n' "$running" | grep -Fxq "$service"; then
			die "target service '$service' is still running; stop it before recovery"
		fi
	done
}

stop_writers() {
	"${COMPOSE[@]}" --profile hermes --profile production stop gateway ||
		die "could not stop the target gateway"
	"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight ||
		die "could not stop the target gateway-preflight"
}

check_artifacts() {
	local file present=0
	local files=("$STATE_DIR/rollback.dump" "$STATE_DIR/target-pre-rollback.snapshot")
	for file in "${files[@]}"; do
		if [[ -e "$file" || -e "$file.sha256" ]]; then
			present=1
		fi
	done
	if [[ "$present" == "0" ]]; then
		return 1
	fi
	for file in "${files[@]}"; do
		require_file "$file"
		require_file "$file.sha256"
		sha256sum -c "$file.sha256" >/dev/null ||
			die "$file does not match its recorded hash"
	done
	return 0
}

require_recovery_inputs() {
	if check_artifacts; then
		echo "recover: rollback dump and target snapshot verified; default RPO=0 (reverse restore)" >&2
		printf 'reverse-restore\n'
		return 0
	fi
	[[ "${RPO_MODE:-}" == "smoke-only" ]] ||
		die "no rollback artifacts ($STATE_DIR/rollback.dump, $STATE_DIR/target-pre-rollback.snapshot); the default is reverse restore. Set RPO_MODE=smoke-only only with recorded owner approval"
	echo "recover: RPO=smoke-only approved by the operator -> the target database is dropped" >&2
	printf 'smoke-only\n'
}

mode="${1:-}"
case "$mode" in
stop | target | source) ;;
*) usage ;;
esac

require_file "$CADDYFILE"
[[ -e "$TLS_FAILED" ]] ||
	die "no issuance failure recorded ($TLS_FAILED); this guard only covers TLS/ACME failures"
if grep -Fqx "$BEGIN_MARK" "$CADDYFILE" || grep -Fqx "$END_MARK" "$CADDYFILE"; then
	die "managed block is still present in $CADDYFILE; run TLS_FAILURE=1 deploy/hermes/caddy_site.sh rollback first"
fi

if [[ "$mode" == "stop" ]]; then
	stop_writers
	require_gateway_stopped
	echo "recover: gateway stopped, managed block removed, TLS issue recorded; skip maintenance (it would restart ACME)"
	echo "recover: OK mode=stop; next: 6.2 freeze/snapshot/dump without maintenance"
	exit 0
fi

require_gateway_stopped
rpo="$(require_recovery_inputs)" || exit 1

case "$mode" in
target)
	echo "recover: DNS still points at the target -> run 6.3 reverse restore NOW, verify source health,"
	echo "recover: and only then let the owner switch DNS to source (never switch before source is ready)"
	;;
source)
	echo "recover: DNS already points at the source -> do not switch it again;"
	echo "recover: run or confirm 6.3 reverse restore and verify source health before 6.4"
	;;
esac

echo "recover: OK mode=$mode tls_failed=yes managed_block=absent gateway=stopped rpo=$rpo"
