#!/usr/bin/env python3
"""Writer/connection guards for the hermes-orenda migration.

The guards never drop a database. `preflight` and `final` only report state.
`freeze` may terminate known plain `idle` sessions (and then re-check that the
databases are empty) so a dump cannot race a session that starts writing;
active/transactional sessions always abort. `terminate-idle` remains the
explicit pre-restore helper for the working database.

Phases:
  preflight      -- the throwaway preflight gateway is stopped and
                    `webaccess_preflight` has no active/transactional sessions;
  final          -- both gateways are stopped, neither the working database nor
                    `webaccess_preflight` has active/transactional sessions,
                    and the working database still has no user tables;
  freeze         -- both gateways are stopped, non-idle sessions abort the
                    guard, idle sessions are terminated and both databases are
                    re-checked empty before a target dump during rollback;
  terminate-idle -- re-run the final guard, then terminate only idle sessions
                    in the working database (`$POSTGRES_DB`).

The preflight database is always addressed by its literal name; it is never
confused with `$POSTGRES_DB`.

Usage:
    python3 deploy/hermes/preflight_guard.py preflight
    python3 deploy/hermes/preflight_guard.py final
    python3 deploy/hermes/preflight_guard.py freeze
    python3 deploy/hermes/preflight_guard.py terminate-idle

Every Compose call carries the profiles the guard addresses explicitly
(`GUARD_PROFILES`), so the commands above work without an ambient
`COMPOSE_PROFILES`. Enabling a profile only defines its services; it never
starts one.

Exit codes: 0 = guard satisfied, 1 = unsafe state, 2 = usage/runtime error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

PREFLIGHT_DB = "webaccess_preflight"
SYSTEM_DBS = {"postgres", "template0", "template1"}
# Services the guard addresses live behind profiles: postgres/searxng/crawl4ai
# -> hermes, gateway -> production, gateway-preflight -> preflight. Passing
# them on every call keeps `ps`/`exec` resolvable without an ambient
# COMPOSE_PROFILES; otherwise `docker compose ps -q gateway-preflight` fails
# with "no such service: crawl4ai" (its depends_on target stays undefined).
# `--profile` only defines a service; it never starts one.
GUARD_PROFILES = ("hermes", "production", "preflight")
# Only a plain `idle` session may be terminated; every other state blocks the
# guard. Empty output with rc=0 means no session, anything else is an error.

SESSION_SQL = (
    "select coalesce(state, 'unknown') || '=' || count(*) "
    "from pg_stat_activity where datname = current_database() "
    "and pid <> pg_backend_pid() and backend_type = 'client backend' "
    "group by state order by 1"
)

TABLE_SQL = (
    "select count(*) from information_schema.tables "
    "where table_schema not in ('pg_catalog', 'information_schema')"
)


class GuardError(AssertionError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise GuardError(message)


def compose_command(root: str, *args: str) -> list[str]:
    profiles = [item for profile in GUARD_PROFILES for item in ("--profile", profile)]
    return [
        "docker",
        "compose",
        "--project-directory",
        root,
        "--project-name",
        "webaccess-ai-hermes",
        "-f",
        f"{root}/docker-compose.yml",
        "-f",
        f"{root}/deploy/hermes/docker-compose.hermes.yml",
        *profiles,
        *args,
    ]


def run(command: list[str], check: bool = True) -> str:
    result = subprocess.run(command, text=True, capture_output=True)
    if check and result.returncode != 0:
        raise GuardError(f"command failed: {' '.join(command[:6])} ...: {result.stderr.strip()}")
    return result.stdout


def psql(root: str, database: str, sql: str) -> str:
    """Run SQL in `database`; the database name is passed as $1, not spliced."""
    return run(
        compose_command(
            root,
            "exec",
            "-T",
            "postgres",
            "sh",
            "-c",
            'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -Atc "$2"',
            "sh",
            database,
            sql,
        )
    )


def container_running(root: str, service: str) -> bool:
    # Fail closed: a non-zero `compose ps` is an error, not "stopped". Only an
    # empty stdout from a successful command means the service is not running.
    output = run(compose_command(root, "ps", "-q", "--status", "running", service))
    return bool(output.strip())


def parse_counts(output: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for line in output.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        state, _, number = line.rpartition("=")
        try:
            counts[state] = int(number)
        except ValueError:
            continue
    return counts


def non_idle(counts: dict[str, int]) -> dict[str, int]:
    return {state: count for state, count in counts.items() if state != "idle" and count}


def final_problems(
    running: dict[str, bool],
    sessions: dict[str, dict[str, int]],
    tables: dict[str, int],
    working_db: str,
) -> list[str]:
    """Pure safety decision, unit-testable without Docker."""
    problems: list[str] = []
    for service in ("gateway", "gateway-preflight"):
        if running.get(service, False):
            problems.append(f"container {service} is still running")
    for database, counts in sessions.items():
        active = non_idle(counts)
        if active:
            problems.append(f"{database} has non-idle sessions: {active}")
    if tables.get(working_db, 0) != 0:
        problems.append(
            f"working database {working_db} is not empty ({tables[working_db]} user tables)"
        )
    return problems


def freeze_problems(running: dict[str, bool], sessions: dict[str, dict[str, int]]) -> list[str]:
    """Pure writer-freeze decision for a populated database (rollback dump).

    Any remaining client session blocks the dump: an idle one could start a
    write after the guard returned.
    """
    problems: list[str] = []
    for service in ("gateway", "gateway-preflight"):
        if running.get(service, False):
            problems.append(f"container {service} is still running")
    for database, counts in sessions.items():
        if counts:
            problems.append(f"{database} still has client sessions: {counts}")
    return problems


def check_working_database_name(working_db: str) -> None:
    require(
        working_db not in SYSTEM_DBS and bool(working_db),
        f"refusing system database {working_db!r}",
    )


def working_database(root: str) -> str:
    value = run(
        compose_command(root, "exec", "-T", "postgres", "sh", "-c", 'printf %s "$POSTGRES_DB"')
    ).strip()
    check_working_database_name(value)
    return value


def command_preflight(root: str) -> None:
    require(not container_running(root, "gateway-preflight"), "gateway-preflight is still running")
    counts = parse_counts(psql(root, PREFLIGHT_DB, SESSION_SQL))
    active = non_idle(counts)
    require(not active, f"{PREFLIGHT_DB} has non-idle sessions: {active}")
    print(f"preflight: OK ({PREFLIGHT_DB} has no non-idle sessions)")


def command_final(root: str) -> None:
    database = working_database(root)
    running = {
        "gateway": container_running(root, "gateway"),
        "gateway-preflight": container_running(root, "gateway-preflight"),
    }
    sessions = {
        database: parse_counts(psql(root, database, SESSION_SQL)),
        PREFLIGHT_DB: parse_counts(psql(root, PREFLIGHT_DB, SESSION_SQL)),
    }
    tables = {
        database: int(psql(root, database, TABLE_SQL).strip() or "0"),
        PREFLIGHT_DB: int(psql(root, PREFLIGHT_DB, TABLE_SQL).strip() or "0"),
    }
    problems = final_problems(running, sessions, tables, database)
    require(not problems, "; ".join(problems))
    print(f"final: OK (both gateways stopped, {database} empty, no non-idle sessions)")


def terminate_idle(root: str, database: str) -> int:
    sql = (
        "select count(*) from ("
        "select pg_terminate_backend(pid) from pg_stat_activity "
        "where datname = current_database() and pid <> pg_backend_pid() "
        "and backend_type = 'client backend' and state = 'idle'"
        ") terminated"
    )
    return int(psql(root, database, sql).strip() or "0")


def command_freeze(root: str) -> None:
    database = working_database(root)
    databases = (database, PREFLIGHT_DB)
    running = {
        "gateway": container_running(root, "gateway"),
        "gateway-preflight": container_running(root, "gateway-preflight"),
    }
    for name in databases:
        counts = parse_counts(psql(root, name, SESSION_SQL))
        active = non_idle(counts)
        require(not active, f"{name} has non-idle sessions: {active}")
        if counts.get("idle"):
            terminated = terminate_idle(root, name)
            print(f"freeze: terminated {terminated} idle session(s) in {name}")
        # Re-check immediately: another client may have reconnected.
        counts = parse_counts(psql(root, name, SESSION_SQL))
        require(
            not counts,
            f"{name} still has client sessions after idle termination: {counts}; "
            "retry when clients are gone",
        )
    problems = freeze_problems(running, {name: {} for name in databases})
    require(not problems, "; ".join(problems))
    print(f"freeze: OK (both gateways stopped, no client sessions in {database}/{PREFLIGHT_DB})")


def command_terminate_idle(root: str) -> None:
    command_final(root)
    database = working_database(root)
    terminated = terminate_idle(root, database)
    print(f"terminate-idle: {terminated} idle session(s) terminated in {database}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="/srv/webaccess-ai")
    parser.add_argument("phase", choices=("preflight", "final", "freeze", "terminate-idle"))
    args = parser.parse_args(argv)

    try:
        if args.phase == "preflight":
            command_preflight(args.root)
        elif args.phase == "final":
            command_final(args.root)
        elif args.phase == "freeze":
            command_freeze(args.root)
        else:
            command_terminate_idle(args.root)
    except (GuardError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
