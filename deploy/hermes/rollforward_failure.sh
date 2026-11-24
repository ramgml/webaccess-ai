#!/usr/bin/env bash
# Return the target to a safe state after a failed roll-forward (runbook 6.5.3).
#
# This is the failure branch of 6.5.3 and it is self-contained: it builds the
# full Compose invocation itself, so it can run in a fresh shell without the
# `COMPOSE` variable from 6.5.2 (`set -u` would otherwise abort the handler
# before the gateway is stopped).
#
# Behaviour:
#   * certificate already issued -> keep answering a controlled 503: the site
#     goes to `maintenance` first, the gateway is stopped afterwards;
#   * `state.tls_failed` recorded -> never re-add the hostname: only `rollback`
#     (removing the managed block) plus the gateway stop;
#   * a failing Caddy step still stops the gateway and exits non-zero.
#
# Usage (host: hermes-orenda):
#   deploy/hermes/rollforward_failure.sh
#
# Environment:
#   WAI_ROOT   /srv/webaccess-ai
#   STATE_DIR  /root/webaccess-migration
#   CADDYFILE  /etc/caddy/Caddyfile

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

die() {
	echo "FAIL: $*" >&2
	exit 1
}

[[ -s "$CADDYFILE" ]] || die "missing or empty Caddyfile: $CADDYFILE"
[[ -x "$CADDY_SITE" ]] || die "missing caddy_site.sh: $CADDY_SITE"

rc=0
if [[ -e "$TLS_FAILED" ]]; then
	echo "rollforward failure: issuance failure recorded; removing the managed block" >&2
	"$CADDY_SITE" rollback || rc=1
elif ! "$CADDY_SITE" maintenance; then
	echo "rollforward failure: maintenance failed; removing the managed block" >&2
	rc=1
	"$CADDY_SITE" rollback || rc=1
fi

"${COMPOSE[@]}" --profile hermes --profile production stop gateway || rc=1
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight || rc=1

if [[ "$rc" != "0" ]]; then
	die "rollforward failure handler could not restore the safe state; inspect Caddy and the gateway before retrying"
fi

echo "rollforward failure: target is safe (state=$(cat "$STATE_DIR/state.kind" 2>/dev/null || echo unknown), gateway stopped); fix the cause before retrying 6.5.1-6.5.3"
