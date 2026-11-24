#!/usr/bin/env bash
# Deterministic preflight comparison.
#
# The live source keeps serving writers while the preflight dump is taken, so a
# plain logical snapshot diff is racy. This script:
#   * always compares the source schema before/after the dump and the restored
#     schema (an exact, quiescent comparison);
#   * always checks absolute invariants in the restored database;
#   * compares the logical source/restored snapshots only when the source did
#     not change during the dump (before == after). Otherwise it reports
#     `schema+invariants` and explicitly skips the exact logical diff.
#
# The final cutover comparison (runbook 4.4) stays exact because the source is
# quiesced there; never replace that check with this script.
#
# Usage:
#   deploy/hermes/compare_preflight_snapshot.sh \
#     --before source-preflight.snapshot \
#     --after source-preflight-after.snapshot \
#     --restored preflight.snapshot \
#     --schema-before source-preflight.schema \
#     --schema-after source-preflight-after.schema \
#     --schema-restored preflight.schema \
#     --invariants preflight.invariants

set -euo pipefail

die() {
	echo "FAIL: $*" >&2
	exit 1
}

usage() {
	echo "usage: $0 --before FILE --after FILE --restored FILE --schema-before FILE --schema-after FILE --schema-restored FILE --invariants FILE" >&2
	exit 2
}

before=""
after=""
restored=""
schema_before=""
schema_after=""
schema_restored=""
invariants=""

while [[ $# -gt 0 ]]; do
	case "$1" in
	--before) before="${2:-}"; shift 2 ;;
	--after) after="${2:-}"; shift 2 ;;
	--restored) restored="${2:-}"; shift 2 ;;
	--schema-before) schema_before="${2:-}"; shift 2 ;;
	--schema-after) schema_after="${2:-}"; shift 2 ;;
	--schema-restored) schema_restored="${2:-}"; shift 2 ;;
	--invariants) invariants="${2:-}"; shift 2 ;;
	-h | --help) usage ;;
	*) usage ;;
	esac
done

for file in "$before" "$after" "$restored" "$schema_before" "$schema_after" \
	"$schema_restored" "$invariants"; do
	[[ -n "$file" ]] || usage
	[[ -s "$file" ]] || die "missing or empty input: $file"
done

require_invariant() {
	local expected="$1"
	grep -Fxq "$expected" "$invariants" ||
		die "invariant not satisfied: expected '$expected' in $invariants"
}

# Schema comparisons are deterministic: the source must not change DDL during
# the dump, and the restored schema must match it exactly.
if ! diff -u "$schema_before" "$schema_after" >&2; then
	die "source schema changed while the preflight dump was running; wait for a stable schema and retry"
fi
if ! diff -u "$schema_before" "$schema_restored" >&2; then
	die "restored schema differs from the source schema"
fi

require_invariant 'alembic_rows|1'
require_invariant 'alembic_version|0005'
require_invariant 'orphan_api_keys|0'
require_invariant 'orphan_usage_provider|0'
require_invariant 'orphan_usage_token|0'
require_invariant 'empty_key_mask|0'
require_invariant 'duplicate_provider_type|0'

if cmp -s "$before" "$after"; then
	if ! diff -u "$before" "$restored" >&2; then
		die "logical snapshot differs from the restored database; source was unchanged during the dump"
	fi
	echo "compare: exact (source unchanged during dump; schema + logical + invariants)"
else
	echo "compare: schema+invariants (source changed during dump; exact logical diff intentionally skipped)"
fi
