#!/usr/bin/env python3
"""Target runtime secret gate. Never prints secret values.

`check` validates the production `.env` and the SearXNG settings file on the
target without reading or echoing individual secret values:

  * `.env` exists, is owned by the expected user and is mode 0600;
  * FERNET_KEY, ADMIN_PASSWORD, POSTGRES_PASSWORD and CRAWL4AI_API_TOKEN are
    present, non-empty and not one of the repository/compose defaults;
  * FERNET_KEY matches a fingerprint recorded from the source host;
  * the SearXNG `server.secret_key` is not a shipped default and the file is
    not world-readable.

`fingerprint` prints only a domain-separated SHA-256 of FERNET_KEY. The same
fingerprint is computed on the source and on the target and compared; the key
itself never leaves the host. This is a portable equivalent of the EnvSitter
fingerprint (EnvSitter may be used instead when it is installed).

`--dummy` is for local fixture tests only. It relaxes the recorded fingerprint
requirement but still checks file shape and defaults. It refuses to run when
HERMES_TARGET_ENV_PRODUCTION=1.

Usage:
    check_target_env.py check [--env-file PATH] [--searxng-settings PATH]
                               [--owner USER] [--expected-fernet-fingerprint HEX]
                               [--dummy]
    check_target_env.py fingerprint [--env-file PATH] [--dummy]

Exit codes: 0 = OK, 1 = failure, 2 = usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import pwd
import re
import stat
import sys
from pathlib import Path

REQUIRED_KEYS = (
    "FERNET_KEY",
    "ADMIN_PASSWORD",
    "POSTGRES_PASSWORD",
    "CRAWL4AI_API_TOKEN",
)

DEFAULT_SECRETS = {
    "",
    "change-me",
    "changeme",
    "change_me",
    "gateway",
    "password",
    "admin",
    "secret",
    "test",
    "dev-insecure",
}

DEFAULT_SEARXNG_SECRETS = {
    "",
    "CHANGE_ME_secret",
    "changeme",
    "ultrasecretkey",
    "secret",
}

LINE_RE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
SEARXNG_RE = re.compile(r"^\s*secret_key\s*:\s*[\"']?([^\"'\s#]+)", re.MULTILINE)


class GateError(AssertionError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise GateError(message)


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a dotenv file without interpolation and without printing values."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = LINE_RE.match(line)
        if not match:
            continue
        key, value = match.groups()
        if value.startswith(("'", '"')) and value.endswith(value[0]) and len(value) >= 2:
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        values[key] = value
    return values


def fingerprint(value: str) -> str:
    data = b"webaccess-ai-fernet-fingerprint-v1\x00" + value.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def check_mode(path: Path, allowed: set[int], label: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    require(mode in allowed, f"{label} has mode {mode:04o}, expected one of {sorted(allowed)}")


def check_owner(path: Path, expected_user: str) -> None:
    try:
        expected_uid = pwd.getpwnam(expected_user).pw_uid
    except KeyError:
        raise GateError(f"expected owner {expected_user!r} does not exist") from None
    actual_uid = path.stat().st_uid
    require(actual_uid == expected_uid, f"owner uid {actual_uid} != expected {expected_uid}")


def command_check(args: argparse.Namespace) -> None:
    env_file = Path(args.env_file)
    searxng_file = Path(args.searxng_settings)

    require(env_file.is_file(), f"missing runtime env file: {env_file}")
    check_owner(env_file, args.owner)
    check_mode(env_file, {0o600}, "runtime env file")

    values = parse_env_file(env_file)
    for key in REQUIRED_KEYS:
        require(key in values, f"{key} is missing")
        value = values[key]
        require(bool(value), f"{key} is empty")
        require(value.strip().lower() not in DEFAULT_SECRETS, f"{key} uses a default value")

    if args.dummy:
        require(
            os.environ.get("HERMES_TARGET_ENV_PRODUCTION") != "1",
            "--dummy must not be used as a production gate",
        )
        print("dummy: local fixture check only; NOT a production gate")
    else:
        require(
            bool(args.expected_fernet_fingerprint),
            "expected FERNET_KEY fingerprint is required for the production gate",
        )
        actual = fingerprint(values["FERNET_KEY"])
        require(
            hmac.compare_digest(actual, args.expected_fernet_fingerprint.lower()),
            "FERNET_KEY fingerprint differs from the recorded source fingerprint",
        )

    require(searxng_file.is_file(), f"missing SearXNG settings: {searxng_file}")
    check_mode(searxng_file, {0o600, 0o640}, "SearXNG settings")
    text = searxng_file.read_text(encoding="utf-8")
    match = SEARXNG_RE.search(text)
    if match is None:
        raise GateError("SearXNG settings have no server.secret_key")
    secret = match.group(1).strip()
    require(secret.lower() not in DEFAULT_SEARXNG_SECRETS, "SearXNG secret_key is a default value")

    print(
        "env: OK (required keys non-empty, no defaults, mode/owner correct, "
        "FERNET fingerprint matches, SearXNG secret non-default)"
    )


def command_fingerprint(args: argparse.Namespace) -> None:
    env_file = Path(args.env_file)
    require(env_file.is_file(), f"missing runtime env file: {env_file}")
    values = parse_env_file(env_file)
    require("FERNET_KEY" in values, "FERNET_KEY is missing")
    require(bool(values["FERNET_KEY"]), "FERNET_KEY is empty")
    print(fingerprint(values["FERNET_KEY"]))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="validate target runtime secrets")
    check.add_argument("--env-file", default="/srv/webaccess-ai/.env")
    check.add_argument("--searxng-settings", default="/srv/webaccess-ai/searxng/settings.yml")
    check.add_argument("--owner", default=os.environ.get("TARGET_ENV_OWNER", "root"))
    check.add_argument("--expected-fernet-fingerprint", default="")
    check.add_argument("--dummy", action="store_true")
    check.set_defaults(func=command_check)

    fp = sub.add_parser("fingerprint", help="print only the FERNET_KEY fingerprint")
    fp.add_argument("--env-file", default="/srv/webaccess-ai/.env")
    fp.add_argument("--dummy", action="store_true")
    fp.set_defaults(func=command_fingerprint)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except GateError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
