#!/usr/bin/env bash
# Keep the Crawl4AI browser warm so the first JS/anti-bot page does not pay
# the ~40s cold start. Renders one trivial page and exits.
#
# Usage: crawl4ai_warmup.sh [url]
# Env:   WAI_ENV_FILE (default /srv/webaccess-ai/.env), CRAWL4AI_URL
set -euo pipefail

ENV_FILE="${WAI_ENV_FILE:-/srv/webaccess-ai/.env}"
BASE_URL="${CRAWL4AI_URL:-http://127.0.0.1:11235}"
PAGE="${1:-https://example.com/}"

token="$(grep -E '^CRAWL4AI_API_TOKEN=' "$ENV_FILE" | cut -d= -f2-)"
if [ -z "$token" ]; then
    echo "CRAWL4AI_API_TOKEN is not set in $ENV_FILE" >&2
    exit 1
fi

curl -fsS --max-time 90 -o /dev/null \
    -X POST "$BASE_URL/crawl" \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -d "{\"urls\":[\"$PAGE\"],\"crawler_config\":{\"type\":\"CrawlerRunConfig\",\"params\":{\"page_timeout\":20000,\"cache_mode\":\"bypass\"}}}"
