#!/usr/bin/env bash
# Verify that the target host has exactly the images audited on the source
# host. Read-only: runs docker image inspect.
#
# Usage (on hermes-orenda, after pull/load):
#   deploy/hermes/check_images.sh
set -euo pipefail

# Image reference -> expected image ID from the source deployment.
EXPECTED=(
	"postgres@sha256:0cefaabd882e42bcb2a2f3dc56d3ce4770560ba62fd7f197f1a2e008fd5731ab|sha256:0cefaabd882e42bcb2a2f3dc56d3ce4770560ba62fd7f197f1a2e008fd5731ab"
	"searxng/searxng@sha256:64936ab0847aae6494d37edf688ce792b262e8467d48ad844c0bf3f899a45249|sha256:64936ab0847aae6494d37edf688ce792b262e8467d48ad844c0bf3f899a45249"
	"unclecode/crawl4ai@sha256:0b05666882bfb67f45d559a5b827839c54127b74aedd723f8ab338a3571b5fc9|sha256:0b05666882bfb67f45d559a5b827839c54127b74aedd723f8ab338a3571b5fc9"
	"webaccess-ai-gateway:sha-49ecf9f|sha256:b0ca3362cdf9ec98dae4595d637f4e41515f90da7ec0a35f70a48e1f237a57c0"
)

fail=0
for item in "${EXPECTED[@]}"; do
	ref="${item%%|*}"
	want="${item##*|}"
	got="$(docker image inspect "$ref" --format '{{.Id}}' 2>/dev/null || true)"
	if [[ -z "$got" ]]; then
		echo "FAIL: missing image $ref" >&2
		fail=1
	elif [[ "$got" != "$want" ]]; then
		echo "FAIL: $ref has ID $got, expected $want" >&2
		fail=1
	else
		echo "OK: $ref -> $got"
	fi
done

if [[ "$fail" -ne 0 ]]; then
	cat >&2 <<'EOF'
STOP: target images do not match the audited source versions. Do not start the
stack and do not fall back to mutable tags. Re-pull the pinned digests or move
the gateway image with docker save/load, then verify the image IDs again.
EOF
	exit 1
fi

echo "images: OK"
