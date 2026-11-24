#!/usr/bin/env bash
# Prepare, activate and roll back the webaccess-ai site in the system Caddyfile.
#
# The script never replaces the whole Caddyfile with the repository snippet:
#   prepare   -- copy the current Caddyfile to a baseline and build a candidate
#                by appending only the marked webaccess-ai block;
#   activate  -- refuse on drift since the baseline, validate, install
#                atomically and reload Caddy;
#   rollback  -- restore the baseline when the current file is still the
#                activated candidate; otherwise remove only the managed block
#                from the current file and keep every neighbouring route.
#
# Every operation is guarded by SHA-256 comparisons and a full Caddy validation
# before the reload. Nothing is written outside CADDYFILE/STATE_DIR.
#
# Usage:
#   deploy/hermes/caddy_site.sh prepare
#   deploy/hermes/caddy_site.sh activate
#   deploy/hermes/caddy_site.sh maintenance
#   deploy/hermes/caddy_site.sh rollback
#
# Environment (defaults are the production target):
#   CADDYFILE     /etc/caddy/Caddyfile
#   STATE_DIR     /root/webaccess-migration
#   BASELINE      $STATE_DIR/Caddyfile.baseline
#   CANDIDATE     $STATE_DIR/Caddyfile.candidate
#   SNIPPET       <repo>/deploy/hermes/Caddyfile.webaccess
#   MAINTENANCE_SNIPPET <repo>/deploy/hermes/Caddyfile.webaccess.maintenance
#   CADDY_BIN     caddy
#   SYSTEMCTL_BIN systemctl
#
# ALLOW_NEIGHBOR_DRIFT=1 is required when rollback detects that routes outside
# the managed block changed after activation. The operator must review the
# diff first; the script still removes only the managed block.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${WAI_ROOT:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
STATE_DIR="${STATE_DIR:-/root/webaccess-migration}"
BASELINE="${BASELINE:-$STATE_DIR/Caddyfile.baseline}"
CANDIDATE="${CANDIDATE:-$STATE_DIR/Caddyfile.candidate}"
SNIPPET="${SNIPPET:-$ROOT/deploy/hermes/Caddyfile.webaccess}"
MAINTENANCE_SNIPPET="${MAINTENANCE_SNIPPET:-$ROOT/deploy/hermes/Caddyfile.webaccess.maintenance}"
CADDY_BIN="${CADDY_BIN:-caddy}"
SYSTEMCTL_BIN="${SYSTEMCTL_BIN:-systemctl}"

BEGIN_MARK="# >>> webaccess-ai managed site >>>"
END_MARK="# <<< webaccess-ai managed site <<<"

die() {
	echo "FAIL: $*" >&2
	exit 1
}

require_file() {
	[[ -s "$1" ]] || die "missing or empty file: $1"
}

sha() {
	sha256sum "$1" | awk '{print $1}'
}

has_mark() {
	grep -Fqx "$BEGIN_MARK" "$1"
}

extract_site() {
	awk -v begin="$BEGIN_MARK" -v end="$END_MARK" '
		$0 == begin { inside = 1 }
		inside      { print }
		$0 == end   { inside = 0 }
	' "$1"
}

strip_site() {
	awk -v begin="$BEGIN_MARK" -v end="$END_MARK" '
		$0 == begin { inside = 1; next }
		$0 == end   { inside = 0; next }
		!inside
	' "$1"
}

validate() {
	"$CADDY_BIN" validate --config "$1" --adapter caddyfile >/dev/null
}

reload() {
	"$SYSTEMCTL_BIN" reload caddy
	"$SYSTEMCTL_BIN" is-active --quiet caddy
}

install_atomic() {
	local src="$1" tmp="$CADDYFILE.new"
	cp "$src" "$tmp"
	chmod 0644 "$tmp"
	mv "$tmp" "$CADDYFILE"
}

prepare() {
	require_file "$CADDYFILE"
	require_file "$SNIPPET"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"

	install -d -m 0700 "$STATE_DIR"
	has_mark "$CADDYFILE" && die "current Caddyfile already contains the managed block"

	if [[ -e "$BASELINE" ]]; then
		require_file "$BASELINE"
		[[ "$(sha "$CADDYFILE")" == "$(sha "$BASELINE")" ]] ||
			die "current Caddyfile drifted from the saved baseline; review it, move the baseline aside and run prepare again"
	else
		cp -a "$CADDYFILE" "$BASELINE"
		chmod 0600 "$BASELINE"
	fi

	local begin_count
	begin_count="$(grep -Fxc "$BEGIN_MARK" "$SNIPPET" || true)"
	[[ "$begin_count" == "1" ]] || die "snippet must contain exactly one begin marker"
	[[ "$(grep -Fxc "$END_MARK" "$SNIPPET" || true)" == "1" ]] ||
		die "snippet must contain exactly one end marker"

	cp -a "$BASELINE" "$CANDIDATE"
	chmod 0600 "$CANDIDATE"
	extract_site "$SNIPPET" >>"$CANDIDATE"
	has_mark "$CANDIDATE" || die "candidate lacks the managed block"
	validate "$CANDIDATE"

	sha "$BASELINE" >"$BASELINE.sha256"
	sha "$CANDIDATE" >"$CANDIDATE.sha256"
	echo "prepared baseline=$BASELINE candidate=$CANDIDATE"
	echo "baseline_sha256=$(cat "$BASELINE.sha256")"
	echo "candidate_sha256=$(cat "$CANDIDATE.sha256")"
}

check_recorded_hash() {
	local file="$1" sidecar="$2"
	[[ -s "$sidecar" ]] || die "missing recorded hash: $sidecar"
	[[ "$(sha "$file")" == "$(cat "$sidecar")" ]] ||
		die "$file does not match $(basename "$sidecar")"
}

activated_sha() {
	local sidecar="$STATE_DIR/activated.sha256"
	[[ -s "$sidecar" ]] ||
		die "missing $sidecar; activation record is required to detect drift"
	local recorded
	recorded="$(cat "$sidecar")"
	[[ "$recorded" =~ ^[0-9a-f]{64}$ ]] || die "invalid $sidecar"
	printf '%s\n' "$recorded"
}

activate() {
	require_file "$CADDYFILE"
	require_file "$BASELINE"
	require_file "$CANDIDATE"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"

	check_recorded_hash "$BASELINE" "$BASELINE.sha256"
	check_recorded_hash "$CANDIDATE" "$CANDIDATE.sha256"
	[[ "$(sha "$CADDYFILE")" == "$(sha "$BASELINE")" ]] ||
		die "Caddyfile drifted after prepare; run prepare again instead of activating a stale candidate"
	has_mark "$CANDIDATE" || die "candidate lacks the managed block"
	validate "$CANDIDATE"

	install_atomic "$CANDIDATE"
	if ! reload; then
		install_atomic "$BASELINE"
		validate "$CADDYFILE" || true
		"$SYSTEMCTL_BIN" reload caddy || true
		die "Caddy reload failed; baseline restored, investigate before retrying"
	fi
	[[ "$(sha "$CADDYFILE")" == "$(sha "$CANDIDATE")" ]] ||
		die "activated Caddyfile does not match the candidate"
	sha "$CADDYFILE" >"$STATE_DIR/activated.sha256"
	echo "activated_sha256=$(cat "$STATE_DIR/activated.sha256")"
}

maintenance() {
	require_file "$CADDYFILE"
	require_file "$BASELINE"
	require_file "$CANDIDATE"
	require_file "$MAINTENANCE_SNIPPET"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"

	local current_sha baseline_sha activated maintenance_file
	current_sha="$(sha "$CADDYFILE")"
	baseline_sha="$(sha "$BASELINE")"
	if [[ "$current_sha" == "$baseline_sha" ]]; then
		die "Caddyfile is still the baseline; activate the site before maintenance"
	fi
	activated="$(activated_sha)"
	maintenance_file="$STATE_DIR/Caddyfile.maintenance"
	if [[ -s "$maintenance_file" && "$current_sha" == "$(sha "$maintenance_file")" ]]; then
		echo "maintenance: already active"
		return 0
	fi
	[[ "$current_sha" == "$activated" ]] ||
		die "Caddyfile differs from the activated candidate; review drift before maintenance"
	cp -a "$CADDYFILE" "$STATE_DIR/Caddyfile.pre-maintenance"
	chmod 0600 "$STATE_DIR/Caddyfile.pre-maintenance"
	cp -a "$BASELINE" "$maintenance_file"
	chmod 0600 "$maintenance_file"
	extract_site "$MAINTENANCE_SNIPPET" >>"$maintenance_file"
	has_mark "$maintenance_file" || die "maintenance snippet lacks the managed block"
	validate "$maintenance_file"

	install_atomic "$maintenance_file"
	if ! reload; then
		install_atomic "$STATE_DIR/Caddyfile.pre-maintenance"
		"$SYSTEMCTL_BIN" reload caddy || true
		die "Caddy reload failed; activated candidate restored, investigate before retrying"
	fi
	[[ "$(sha "$CADDYFILE")" == "$(sha "$maintenance_file")" ]] ||
		die "maintenance Caddyfile does not match the prepared file"
	echo "maintenance: target returns 503 for the production name"
}

rollback() {
	require_file "$CADDYFILE"
	require_file "$BASELINE"
	require_file "$CANDIDATE"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"

	local current_sha baseline_sha activated rollback_file
	current_sha="$(sha "$CADDYFILE")"
	baseline_sha="$(sha "$BASELINE")"
	rollback_file="$STATE_DIR/Caddyfile.rollback"

	if [[ "$current_sha" == "$baseline_sha" ]]; then
		echo "rollback: Caddyfile is already the baseline; nothing to change"
		return 0
	fi

	activated="$(activated_sha)"
	if [[ "$current_sha" == "$activated" ]]; then
		rollback_file="$BASELINE"
		has_mark "$rollback_file" && die "baseline unexpectedly contains the managed block"
		validate "$rollback_file"
	else
		echo "current Caddyfile differs from the activated candidate; removing only the managed block" >&2
		if has_mark "$CADDYFILE"; then
			strip_site "$CADDYFILE" >"$rollback_file"
			has_mark "$rollback_file" && die "managed block still present after removal"
			validate "$rollback_file"
		else
			echo "managed block already absent; nothing to remove"
			return 0
		fi

		local current_neighbors baseline_neighbors
		current_neighbors="$(strip_site "$CADDYFILE" | sha256sum | awk '{print $1}')"
		baseline_neighbors="$(strip_site "$BASELINE" | sha256sum | awk '{print $1}')"
		if [[ "$current_neighbors" != "$baseline_neighbors" ]]; then
			echo "neighbour routes changed since the baseline:" >&2
			echo "  current:  $current_neighbors" >&2
			echo "  baseline: $baseline_neighbors" >&2
			if [[ "${ALLOW_NEIGHBOR_DRIFT:-0}" != "1" ]]; then
				die "review the neighbour diff; rerun with ALLOW_NEIGHBOR_DRIFT=1 to remove only the managed block"
			fi
		fi
	fi

	install_atomic "$rollback_file"
	if ! reload; then
		die "Caddy reload failed after rollback; restore a reviewed file manually and do not reopen the site"
	fi
	has_mark "$CADDYFILE" && die "managed block is still present after rollback"
	echo "rolled back; Caddyfile sha256=$(sha "$CADDYFILE")"
}

case "${1:-}" in
prepare) prepare ;;
activate) activate ;;
maintenance) maintenance ;;
rollback) rollback ;;
*)
	echo "usage: $0 {prepare|activate|maintenance|rollback}" >&2
	exit 2
	;;
esac
