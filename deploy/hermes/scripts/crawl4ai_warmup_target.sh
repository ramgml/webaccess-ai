#!/usr/bin/env bash
# Warm the Crawl4AI browser on hermes-orenda.
#
# The target does not publish 11235 on the host, so the warm-up request runs
# inside the Crawl4AI container over the Compose network/local loopback. The
# API token stays in the container environment and is never printed.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/hermes/scripts/compose_common.sh
source "$SCRIPT_DIR/compose_common.sh"

"${COMPOSE[@]}" --profile hermes exec -T crawl4ai sh -c '
	set -eu
	curl -fsS --max-time 90 -o /dev/null \
		-X POST "http://127.0.0.1:11235/crawl" \
		-H "Authorization: Bearer $CRAWL4AI_API_TOKEN" \
		-H "Content-Type: application/json" \
		-d "{\"urls\":[\"https://example.com/\"],\"crawler_config\":{\"type\":\"CrawlerRunConfig\",\"params\":{\"page_timeout\":20000,\"cache_mode\":\"bypass\"}}}"
'
