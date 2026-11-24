#!/usr/bin/env bash
# Fail-closed gate for the ACME/TLS issuance-failure recovery (runbook 4.6).
#
# A failed issuance leaves three invariants on the target no matter where DNS
# points:
#   * `state.tls_failed` is recorded by the guarded cleanup (`TLS_FAILURE=1`);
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
#   cleanup stop both gateways first, then `TLS_FAILURE=1 rollback`, then verify
#           marker/block/stopped state; errors are accumulated but never skip a
#           later step, and success requires all three invariants
#   target  invariants plus verified rollback dump/target snapshot; run it after
#           the dump and before 6.3/DNS
#   source  invariants plus verified inputs or the smoke-only approval; run it
#           once DNS is back on the source
#
# Usage (host: hermes-orenda):
#   deploy/hermes/recover_issuance_failure.sh cleanup
#   deploy/hermes/recover_issuance_failure.sh target
#   deploy/hermes/recover_issuance_failure.sh source
#
# Environment:
#   WAI_ROOT   /srv/webaccess-ai
#   STATE_DIR  /root/webaccess-migration
#   CADDYFILE  /etc/caddy/Caddyfile
#   CADDY_SITE <repo>/deploy/hermes/caddy_site.sh
#   RPO_MODE   smoke-only (only with written owner approval)

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${WAI_ROOT:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
STATE_DIR="${STATE_DIR:-/root/webaccess-migration}"
CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
CADDY_SITE="${CADDY_SITE:-$ROOT/deploy/hermes/caddy_site.sh}"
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
	echo "usage: $0 {cleanup|target|source}" >&2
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

# Both stops are always attempted and their status is accumulated: a failing
# Caddy step must never leave a writer running.
stop_writers() {
	local rc=0
	"${COMPOSE[@]}" --profile hermes --profile production stop gateway || rc=1
	"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight || rc=1
	return "$rc"
}

has_managed_block() {
	grep -Fqx "$BEGIN_MARK" "$1" || grep -Fqx "$END_MARK" "$1"
}

record_failure_marker() {
	[[ -e "$TLS_FAILED" ]] && return 0
	install -d -m 0700 "$STATE_DIR" 2>/dev/null || true
	umask 077
	printf '%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$TLS_FAILED"
}

# Single guarded cleanup for a failed issuance: stop the gateways first, roll
# Caddy back with the failure marker, then verify every invariant. Errors are
# accumulated so the next step always runs; success is reported only when the
# marker exists, the managed block is gone and both gateways are stopped.
cleanup() {
	local rc=0 running service
	stop_writers || rc=1

	if [[ -x "$CADDY_SITE" ]] && [[ -s "$CADDYFILE" ]]; then
		TLS_FAILURE=1 "$CADDY_SITE" rollback || rc=1
	else
		[[ -x "$CADDY_SITE" ]] ||
			echo "FAIL: missing caddy_site.sh: $CADDY_SITE" >&2
		[[ -s "$CADDYFILE" ]] ||
			echo "FAIL: missing or empty Caddyfile: $CADDYFILE" >&2
		rc=1
	fi
	record_failure_marker || {
		echo "FAIL: could not record $TLS_FAILED" >&2
		rc=1
	}

	if ! running="$(compose_running_services)"; then
		echo "FAIL: docker compose ps failed; cannot prove the gateways are stopped" >&2
		running=""
		rc=1
	fi
	for service in gateway gateway-preflight; do
		if printf '%s\n' "$running" | grep -Fxq "$service"; then
			echo "FAIL: target service '$service' is still running" >&2
			rc=1
		fi
	done
	if [[ ! -e "$TLS_FAILED" ]]; then
		echo "FAIL: issuance marker was not recorded: $TLS_FAILED" >&2
		rc=1
	fi
	if [[ -s "$CADDYFILE" ]] && has_managed_block "$CADDYFILE"; then
		echo "FAIL: managed block is still present in $CADDYFILE" >&2
		rc=1
	fi

	[[ "$rc" == "0" ]] ||
		die "cleanup incomplete: gateways/Caddy state is not safe; inspect before retrying"
	echo "cleanup: OK gateways stopped, managed block removed, TLS issue recorded in $TLS_FAILED"
	echo "cleanup: next: 6.2 freeze/snapshot/dump without maintenance"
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
cleanup | target | source) ;;
*) usage ;;
esac

# Cleanup never trusts the marker, the Caddyfile or the block state: it stops
# the writers first and only then verifies them.
if [[ "$mode" == "cleanup" ]]; then
	cleanup
	exit 0
fi

require_file "$CADDYFILE"
[[ -e "$TLS_FAILED" ]] ||
	die "no issuance failure recorded ($TLS_FAILED); this guard only covers TLS/ACME failures"
if has_managed_block "$CADDYFILE"; then
	die "managed block is still present in $CADDYFILE; run deploy/hermes/recover_issuance_failure.sh cleanup first"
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
