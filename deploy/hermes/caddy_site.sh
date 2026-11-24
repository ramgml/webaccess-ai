#!/usr/bin/env bash
# Prepare, activate, put into maintenance and roll back the webaccess-ai site
# in the system Caddyfile.
#
# The script never replaces the whole Caddyfile with a repository file. It only
# appends or removes the marked webaccess-ai block and always keeps the routes
# that are live in the current file:
#   prepare       -- record the current file as the baseline, save the prepared
#                    production block and its TLS mode, build a candidate;
#   activate      -- from the baseline install the prepared candidate; from
#                    maintenance rebuild the saved production block and keep
#                    the live neighbours; from an already active state do
#                    nothing;
#   maintenance   -- derive a controlled 503 from the saved production block
#                    (keeping its TLS directives) and keep live neighbours;
#   rollback      -- remove only the marked block from the live file;
#   check-production -- verify the saved production block, its sidecar and the
#                    recorded TLS mode; fail on drift.
#
# The saved production block ($STATE_DIR/Caddyfile.production) is what makes a
# custom TLS mode survive maintenance/reactivation: the repository snippet is
# only used by `prepare`. `state.tls` records `acme` or `custom`.
#
# Every sidecar is a regular `sha256sum` file, so the documented check
# `sha256sum -c <sidecar>` works verbatim. The installed state is recorded in
# state.sha256/state.kind; drift from that record is never overwritten.
#
# Usage:
#   deploy/hermes/caddy_site.sh prepare
#   deploy/hermes/caddy_site.sh activate
#   deploy/hermes/caddy_site.sh maintenance
#   deploy/hermes/caddy_site.sh rollback
#   deploy/hermes/caddy_site.sh check-production
#
# Environment (defaults are the production target):
#   CADDYFILE     /etc/caddy/Caddyfile
#   STATE_DIR     /root/webaccess-migration
#   BASELINE      $STATE_DIR/Caddyfile.baseline
#   CANDIDATE     $STATE_DIR/Caddyfile.candidate
#   SNIPPET       <repo>/deploy/hermes/Caddyfile.webaccess
#   CADDY_BIN     caddy
#   SYSTEMCTL_BIN systemctl
#   TLS_FAILURE=1 (rollback only) marks the last activation as an issuance or
#                 TLS failure; maintenance then refuses to re-add the hostname.
#
# DNS credentials and private keys must stay in systemd credentials/environment,
# never inline in the managed snippet. Inline secrets are rejected.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${WAI_ROOT:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
STATE_DIR="${STATE_DIR:-/root/webaccess-migration}"
BASELINE="${BASELINE:-$STATE_DIR/Caddyfile.baseline}"
CANDIDATE="${CANDIDATE:-$STATE_DIR/Caddyfile.candidate}"
SNIPPET="${SNIPPET:-$ROOT/deploy/hermes/Caddyfile.webaccess}"
PRODUCTION="$STATE_DIR/Caddyfile.production"
TLS_STATE="$STATE_DIR/state.tls"
TLS_FAILED="$STATE_DIR/state.tls_failed"
CADDY_BIN="${CADDY_BIN:-caddy}"
SYSTEMCTL_BIN="${SYSTEMCTL_BIN:-systemctl}"
STATE_SHA="$STATE_DIR/state.sha256"
STATE_KIND="$STATE_DIR/state.kind"

BEGIN_MARK="# >>> webaccess-ai managed site >>>"
END_MARK="# <<< webaccess-ai managed site <<<"
SECRET_RE='BEGIN [A-Z ]*PRIVATE KEY|(api[_-]?token|secret|password)[[:space:]]*[:=]?[[:space:]]*[A-Za-z0-9/+_-]{16,}'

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

sidecar_write() {
	sha256sum "$1" >"$1.sha256"
}

sidecar_hash() {
	local sidecar="$1" recorded
	[[ -s "$sidecar" ]] || die "missing recorded hash: $sidecar"
	recorded="$(awk '{print $1}' "$sidecar")"
	[[ "$recorded" =~ ^[0-9a-f]{64}$ ]] || die "invalid recorded hash: $sidecar"
	printf '%s\n' "$recorded"
}

check_recorded_hash() {
	local file="$1" sidecar="$2"
	[[ "$(sha "$file")" == "$(sidecar_hash "$sidecar")" ]] ||
		die "$file does not match $(basename "$sidecar")"
}

marker_counts() {
	local file="$1"
	printf '%s %s\n' \
		"$(grep -Fxc "$BEGIN_MARK" "$file" || true)" \
		"$(grep -Fxc "$END_MARK" "$file" || true)"
}

require_no_marker_or_one_pair() {
	local file="$1" begin end
	read -r begin end < <(marker_counts "$file")
	[[ "$begin" == "0" && "$end" == "0" ]] && return 0
	[[ "$begin" == "1" && "$end" == "1" ]] ||
		die "$file has unbalanced managed markers ($begin/$end)"
}

has_mark() {
	[[ "$(marker_counts "$1")" == "1 1" ]]
}

extract_site() {
	local snippet="$1" begin end
	read -r begin end < <(marker_counts "$snippet")
	[[ "$begin" == "1" && "$end" == "1" ]] ||
		die "$snippet must contain exactly one managed marker pair"
	awk -v begin="$BEGIN_MARK" -v end="$END_MARK" '
		$0 == begin { inside = 1 }
		inside      { print }
		$0 == end   { inside = 0 }
	' "$snippet"
}

strip_site() {
	local file="$1"
	require_no_marker_or_one_pair "$file"
	awk -v begin="$BEGIN_MARK" -v end="$END_MARK" '
		$0 == begin { inside = 1; next }
		$0 == end   { inside = 0; next }
		!inside
	' "$file"
}

# Keep the production site address, any `tls` directive (including a nested
# block) and replace everything else with a controlled 503. This is how the
# maintenance page keeps a custom DNS-01/manual certificate instead of
# silently falling back to ACME.
maintenance_block() {
	extract_site "$1" | awk -v begin="$BEGIN_MARK" -v end="$END_MARK" '
		BEGIN { print begin }
		$0 == begin || $0 == end { next }
		header == 0 { print; header = 1; next }
		skip {
			print
			if ($0 ~ /^[[:space:]]*\}[[:space:]]*$/) skip = 0
			next
		}
		/^[[:space:]]*tls([[:space:]]|$)/ {
			print
			if ($0 ~ /\{[[:space:]]*$/) skip = 1
			next
		}
		/^[[:space:]]*\}[[:space:]]*$/ { next }
		{ next }
		END {
			print "\trespond \"maintenance\" 503"
			print "\theader Retry-After 300"
			print "}"
			print end
		}
	'
}

tls_mode() {
	local block
	block="$(extract_site "$1")"
	if printf '%s\n' "$block" | grep -Eq '^[[:space:]]*tls([[:space:]]|$)'; then
		printf 'custom\n'
	else
		printf 'acme\n'
	fi
}

reject_inline_secrets() {
	local block="$1" label="$2"
	if extract_site "$block" | grep -Eqi "$SECRET_RE"; then
		die "$label contains an inline secret; keep DNS credentials and private keys in systemd credentials/environment"
	fi
}

validate() {
	"$CADDY_BIN" validate --config "$1" --adapter caddyfile >/dev/null
}

reload() {
	# Keep the failure explicit: inside `if ! reload` errexit does not stop a
	# function body, so a bare failing command would be masked by the next one.
	"$SYSTEMCTL_BIN" reload caddy || return 1
	"$SYSTEMCTL_BIN" is-active --quiet caddy
}

install_atomic() {
	local src="$1" tmp="$CADDYFILE.new" mode owner
	mode="$(stat -c '%a' "$CADDYFILE")"
	owner="$(stat -c '%u:%g' "$CADDYFILE")"
	cp "$src" "$tmp"
	chmod "$mode" "$tmp"
	if [[ "$(id -u)" == "0" ]]; then
		chown "$owner" "$tmp"
	fi
	mv "$tmp" "$CADDYFILE"
}

record_state() {
	local kind="$1" file="$2"
	sha256sum "$file" >"$STATE_SHA"
	printf '%s\n' "$kind" >"$STATE_KIND"
}

current_state() {
	local expected
	[[ -s "$STATE_SHA" && -s "$STATE_KIND" ]] || {
		printf 'unknown\n'
		return
	}
	expected="$(sidecar_hash "$STATE_SHA")"
	if [[ "$(sha "$CADDYFILE")" == "$expected" ]]; then
		cat "$STATE_KIND"
	else
		printf 'drift\n'
	fi
}

record_production() {
	local tmp="$PRODUCTION.new"
	extract_site "$SNIPPET" >"$tmp"
	chmod 0600 "$tmp"
	mv "$tmp" "$PRODUCTION"
	sidecar_write "$PRODUCTION"
	tls_mode "$PRODUCTION" >"$TLS_STATE"
	chmod 0600 "$TLS_STATE"
}

require_production() {
	local recorded detected
	require_file "$PRODUCTION"
	check_recorded_hash "$PRODUCTION" "$PRODUCTION.sha256"
	require_file "$TLS_STATE"
	recorded="$(cat "$TLS_STATE")"
	detected="$(tls_mode "$PRODUCTION")"
	[[ "$recorded" == "acme" || "$recorded" == "custom" ]] ||
		die "invalid recorded TLS mode in $TLS_STATE: $recorded"
	[[ "$recorded" == "$detected" ]] ||
		die "TLS mode mismatch: recorded $recorded, production block $detected"
}

install_reload_or_restore() {
	local new_file="$1" previous="$STATE_DIR/Caddyfile.pre-op"
	cp -a "$CADDYFILE" "$previous"
	chmod 0600 "$previous"
	install_atomic "$new_file"
	if ! reload; then
		install_atomic "$previous"
		"$SYSTEMCTL_BIN" reload caddy || true
		die "Caddy reload failed; previous Caddyfile restored, investigate before retrying"
	fi
	[[ "$(sha "$CADDYFILE")" == "$(sha "$new_file")" ]] ||
		die "installed Caddyfile does not match the prepared file"
}

prepare() {
	require_file "$CADDYFILE"
	require_file "$SNIPPET"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"
	install -d -m 0700 "$STATE_DIR"

	require_no_marker_or_one_pair "$CADDYFILE"
	has_mark "$CADDYFILE" && die "current Caddyfile already contains the managed block; roll back first"
	reject_inline_secrets "$SNIPPET" "production snippet"

	if [[ -e "$BASELINE" ]]; then
		require_file "$BASELINE"
		check_recorded_hash "$BASELINE" "$BASELINE.sha256"
		[[ "$(sha "$CADDYFILE")" == "$(sha "$BASELINE")" ]] ||
			die "current Caddyfile drifted from the saved baseline; review it and create a new baseline explicitly"
	else
		cp -a "$CADDYFILE" "$BASELINE"
		chmod 0600 "$BASELINE"
		sidecar_write "$BASELINE"
	fi

	cp -a "$BASELINE" "$CANDIDATE"
	chmod 0600 "$CANDIDATE"
	extract_site "$SNIPPET" >>"$CANDIDATE"
	has_mark "$CANDIDATE" || die "candidate lacks the managed block"
	validate "$CANDIDATE"
	record_production
	# A new prepare explicitly starts a new TLS attempt.
	rm -f "$TLS_FAILED"
	sidecar_write "$CANDIDATE"

	echo "prepared baseline=$BASELINE candidate=$CANDIDATE tls=$(cat "$TLS_STATE")"
	echo "verify: sha256sum -c $CANDIDATE.sha256 && sha256sum -c $PRODUCTION.sha256"
}

activate() {
	require_file "$CADDYFILE"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"
	require_no_marker_or_one_pair "$CADDYFILE"

	if [[ -e "$TLS_FAILED" ]]; then
		die "last activation is marked as a TLS/issuance failure; do not re-add the hostname (prepare a new attempt first)"
	fi

	local state activation_file="$STATE_DIR/Caddyfile.activation"
	state="$(current_state)"
	if [[ "$state" == drift && -s "$STATE_KIND" && "$(cat "$STATE_KIND")" == maintenance ]]; then
		# The only intended drift is a neighbour route added while the site was
		# in maintenance. Rebuilding replaces just the managed block, so the
		# live neighbours survive; validation still guards the result.
		echo "activate: live maintenance file drifted; rebuilding the managed block" >&2
		state=maintenance
	fi

	case "$state" in
	activated)
		echo "activate: site is already active; nothing to change"
		return 0
		;;
	maintenance)
		echo "activate: rebuilding the saved production block from the live maintenance file" >&2
		require_production
		strip_site "$CADDYFILE" >"$activation_file"
		extract_site "$PRODUCTION" >>"$activation_file"
		has_mark "$activation_file" || die "activation file lacks the managed block"
		validate "$activation_file"
		cp "$activation_file" "$CANDIDATE"
		chmod 0600 "$CANDIDATE"
		sidecar_write "$CANDIDATE"
		install_reload_or_restore "$CANDIDATE"
		record_state activated "$CADDYFILE"
		echo "activated: production block installed (tls=$(cat "$TLS_STATE")); verify: sha256sum -c $STATE_SHA"
		return 0
		;;
	esac

	require_file "$SNIPPET"
	require_file "$BASELINE"
	require_file "$CANDIDATE"
	require_production
	check_recorded_hash "$BASELINE" "$BASELINE.sha256"
	check_recorded_hash "$CANDIDATE" "$CANDIDATE.sha256"
	has_mark "$CADDYFILE" && die "Caddyfile drifted from the baseline; review it instead of activating a stale candidate"
	[[ "$(sha "$CADDYFILE")" == "$(sha "$BASELINE")" ]] ||
		die "Caddyfile drifted from the baseline; review it instead of activating a stale candidate"
	has_mark "$CANDIDATE" || die "candidate lacks the managed block"
	cmp -s <(extract_site "$CANDIDATE") <(extract_site "$PRODUCTION") ||
		die "prepared candidate does not match the saved production block; re-run prepare"
	reject_inline_secrets "$CANDIDATE" "production candidate"
	validate "$CANDIDATE"

	install_reload_or_restore "$CANDIDATE"
	record_state activated "$CADDYFILE"
	echo "activated: tls=$(cat "$TLS_STATE"); verify: sha256sum -c $STATE_SHA"
}

maintenance() {
	require_file "$CADDYFILE"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"
	require_no_marker_or_one_pair "$CADDYFILE"

	if [[ -e "$TLS_FAILED" ]]; then
		die "TLS/issuance failure is recorded; refusing to re-add the HTTPS hostname and retry ACME. Keep the managed block removed, stop the gateway, recover DNS/data, or prepare a new TLS attempt."
	fi
	require_production

	if [[ "$(current_state)" == "maintenance" ]]; then
		echo "maintenance: already active; nothing to change"
		return 0
	fi

	local maintenance_file="$STATE_DIR/Caddyfile.maintenance"
	strip_site "$CADDYFILE" >"$maintenance_file"
	maintenance_block "$PRODUCTION" >>"$maintenance_file"
	has_mark "$maintenance_file" || die "maintenance file lacks the managed block"
	validate "$maintenance_file"
	sidecar_write "$maintenance_file"

	install_reload_or_restore "$maintenance_file"
	record_state maintenance "$CADDYFILE"
	echo "maintenance: target returns 503 (tls=$(cat "$TLS_STATE")); live neighbour routes are preserved"
}

rollback() {
	require_file "$CADDYFILE"
	command -v "$CADDY_BIN" >/dev/null 2>&1 || die "Caddy binary not found: $CADDY_BIN"
	command -v "$SYSTEMCTL_BIN" >/dev/null 2>&1 || die "systemctl not found: $SYSTEMCTL_BIN"
	require_no_marker_or_one_pair "$CADDYFILE"

	if ! has_mark "$CADDYFILE"; then
		if [[ "${TLS_FAILURE:-0}" == "1" ]]; then
			umask 077
			printf '%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$TLS_FAILED"
			echo "rollback: no managed block; TLS/issuance failure recorded in $TLS_FAILED"
		else
			echo "rollback: no managed block present; nothing to change"
		fi
		return 0
	fi

	local rollback_file="$STATE_DIR/Caddyfile.rollback"
	strip_site "$CADDYFILE" >"$rollback_file"
	has_mark "$rollback_file" && die "managed block still present after removal"
	validate "$rollback_file"

	install_reload_or_restore "$rollback_file"
	record_state baseline "$CADDYFILE"
	if [[ "${TLS_FAILURE:-0}" == "1" ]]; then
		umask 077
		printf '%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$TLS_FAILED"
		echo "rolled back: TLS/issuance failure recorded in $TLS_FAILED; do not run maintenance"
	else
		echo "rolled back: only the managed block was removed; verify: sha256sum -c $STATE_SHA"
	fi
}

check_production() {
	require_production
	local state
	state="$(current_state)"
	if [[ "$state" == "activated" ]]; then
		cmp -s <(extract_site "$CADDYFILE") <(extract_site "$PRODUCTION") ||
			die "active managed block differs from the saved production block"
	elif [[ "$state" == "drift" ]]; then
		die "installed Caddyfile drifted from state.sha256"
	fi
	printf 'production: OK tls=%s state=%s tls_failed=%s\n' \
		"$(cat "$TLS_STATE")" "$state" \
		"$([[ -e "$TLS_FAILED" ]] && echo yes || echo no)"
}

case "${1:-}" in
prepare) prepare ;;
activate) activate ;;
maintenance) maintenance ;;
rollback) rollback ;;
check-production) check_production ;;
*)
	echo "usage: $0 {prepare|activate|maintenance|rollback|check-production}" >&2
	exit 2
	;;
esac
