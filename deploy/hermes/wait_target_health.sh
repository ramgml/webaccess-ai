#!/usr/bin/env bash
# Bounded TLS/health wait for the target before an ACME cutover decision.
#
# Run it under an external `timeout` as well:
#   timeout 180 deploy/hermes/wait_target_health.sh
#
# A non-zero exit means the expected Caddy state was not reached: roll back the
# Caddy candidate and do not touch DNS or data. The script performs read-only
# HTTPS requests against the target IP with the production SNI/Host.
set -euo pipefail

DOMAIN="${SEARCH_DOMAIN:-search-ai-1859.duckdns.org}"
TARGET_IP="${TARGET_IP:-185.250.181.70}"
MAX_ATTEMPTS="${HEALTH_MAX_ATTEMPTS:-36}"
INTERVAL="${HEALTH_INTERVAL:-5}"
CURL_BIN="${CURL_BIN:-curl}"
SLEEP_BIN="${SLEEP_BIN:-sleep}"

attempt=1
while (( attempt <= MAX_ATTEMPTS )); do
	if "$CURL_BIN" -fsS --connect-timeout 5 --max-time 15 \
		--resolve "$DOMAIN:443:$TARGET_IP" \
		"https://$DOMAIN/healthz" >/dev/null; then
		echo "target health: OK ($DOMAIN -> $TARGET_IP)"
		exit 0
	fi
	if (( attempt < MAX_ATTEMPTS )); then
		"$SLEEP_BIN" "$INTERVAL"
	fi
	attempt=$((attempt + 1))
done

echo "FAIL: target TLS/health was not ready after $MAX_ATTEMPTS attempts" >&2
echo "Do not change DNS or data; roll back the Caddy candidate first." >&2
exit 1
