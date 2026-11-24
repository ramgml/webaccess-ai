#!/usr/bin/env bash
# Read-only cutover gate: the production name must still resolve to the source
# host until the agreed DNS switch. Run this immediately before every cutover
# action and after any suspicious event (for example, a premature A change).
#
# Usage:
#   deploy/hermes/check_dns_source.sh
#   EXPECTED_SOURCE_IP=... deploy/hermes/check_dns_source.sh
#   SKIP_HEALTH=1 deploy/hermes/check_dns_source.sh   # after source maintenance starts
#
# The script performs DNS lookups and one HTTPS GET. It changes nothing.
set -euo pipefail

DOMAIN="${SEARCH_DOMAIN:-search-ai-1859.duckdns.org}"
EXPECTED_SOURCE_IP="${EXPECTED_SOURCE_IP:-185.221.23.231}"
RESOLVERS="${DNS_RESOLVERS:-1.1.1.1 8.8.8.8 9.9.9.9}"

fail=0

check_answer() {
	local label="$1"
	shift
	local ips
	ips="$("$@" 2>/dev/null | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | sort -u || true)"

	if [[ -z "$ips" ]]; then
		echo "FAIL [$label]: no A record returned" >&2
		fail=1
		return
	fi
	if [[ "$ips" != "$EXPECTED_SOURCE_IP" ]]; then
		echo "FAIL [$label]: resolves to ${ips//$'\n'/, }, expected $EXPECTED_SOURCE_IP" >&2
		fail=1
		return
	fi
	echo "OK   [$label]: $ips"
}

if command -v dig >/dev/null 2>&1; then
	for resolver in $RESOLVERS; do
		check_answer "dig @$resolver" dig +short "@$resolver" A "$DOMAIN"
	done
	answer="$(dig +noall +answer @1.1.1.1 A "$DOMAIN" 2>/dev/null | head -1 || true)"
	[[ -n "$answer" ]] && echo "info: $answer"
else
	echo "WARN: dig is unavailable; checking the system resolver only" >&2
	check_answer "system resolver" getent ahostsv4 "$DOMAIN"
fi

if [[ "${SKIP_HEALTH:-0}" == "1" ]]; then
	echo "SKIP [public healthz]: SKIP_HEALTH=1 (expected during source maintenance)"
else
	health="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 "https://$DOMAIN/healthz" || true)"
	if [[ "$health" != "200" ]]; then
		echo "FAIL [public healthz]: HTTP ${health:-no response}, expected 200" >&2
		fail=1
	else
		echo "OK   [public healthz]: 200"
	fi
fi

if [[ "$fail" -ne 0 ]]; then
	cat >&2 <<'EOF'

STOP. The production name is not confirmed on the source host, or the public
health check failed. Do not start cutover, do not activate the target Caddy
site and do not change DNS. Record the observation, verify the A record with
the DNS owner and wait for all resolvers/TTL caches to converge.
EOF
	exit 1
fi

if [[ "${SKIP_HEALTH:-0}" == "1" ]]; then
	echo "gate: DNS is on the source host (health check skipped)"
else
	echo "gate: DNS is on the source host; cutover precondition satisfied"
fi
