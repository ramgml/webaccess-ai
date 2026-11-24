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
# The gate requires `dig`, at least two independent resolvers and (unless
# SKIP_HEALTH=1) a public HTTPS health check. The getent fallback exists only
# for static fixtures and explicitly non-production use: set
# DNS_ALLOW_GETENT=1 and accept a single system resolver.
#
# The script performs DNS lookups and one HTTPS GET. It changes nothing.
set -euo pipefail

DOMAIN="${SEARCH_DOMAIN:-search-ai-1859.duckdns.org}"
EXPECTED_SOURCE_IP="${EXPECTED_SOURCE_IP:-185.221.23.231}"
RESOLVERS="${DNS_RESOLVERS:-1.1.1.1 8.8.8.8 9.9.9.9}"

fail=0

v4_filter() {
	# dig +short prints a bare IP; getent ahostsv4 prints "<ip> STREAM <host>".
	# Take the first field when it is an IPv4 address, then dedup.
	awk '$1 ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ { print $1 }' | sort -u
}

check_ips() {
	local label="$1" ips="$2"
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
	read -r -a resolver_list <<<"$RESOLVERS"
	if (( ${#resolver_list[@]} < 2 )); then
		echo "FAIL: at least two resolvers are required; got ${#resolver_list[@]}" >&2
		fail=1
	else
		for resolver in "${resolver_list[@]}"; do
			ips="$(dig +short "@$resolver" A "$DOMAIN" 2>/dev/null | v4_filter || true)"
			check_ips "dig @$resolver" "$ips"
		done
		answer="$(dig +noall +answer "@${resolver_list[0]}" A "$DOMAIN" 2>/dev/null | head -1 || true)"
		[[ -n "$answer" ]] && echo "info: $answer"
	fi
elif [[ "${DNS_ALLOW_GETENT:-0}" == "1" ]]; then
	echo "WARN: dig is unavailable; using the single system resolver (non-production mode)" >&2
	# getent ahostsv4 prints "<ip> STREAM <host>"; take the first field and dedup.
	ips="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | v4_filter || true)"
	check_ips "getent ahostsv4" "$ips"
else
	echo "FAIL: dig is unavailable; install bind-utils/dnsutils or set DNS_ALLOW_GETENT=1 only for a non-production fixture" >&2
	fail=1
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
