#!/usr/bin/env bash
# Restart Crawl4AI on hermes-orenda through the full target Compose stack.
# Used by the nightly systemd timer to drop leaked browser pages/memory.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/hermes/scripts/compose_common.sh
source "$SCRIPT_DIR/compose_common.sh"

"${COMPOSE[@]}" --profile hermes restart crawl4ai
