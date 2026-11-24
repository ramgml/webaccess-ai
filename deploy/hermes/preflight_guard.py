#!/usr/bin/env python3
"""Writer/connection guards for the hermes-orenda migration.

The guards are deliberately non-destructive. They never drop a database and
never terminate a session on their own: they report an unexpected state and
exit non-zero. Only the explicit `terminate-idle` subcommand terminates
sessions, and only after the final guard passed and only for known `idle`
sessions in the configured working database.

Phases:
  preflight      -- the throwaway preflight gateway is stopped and
                    `webaccess_preflight` has no active/transactional sessions;
  final          -- both gateways are stopped, neither the working database nor
                    `webaccess_preflight` has active/transactional sessions,
                    and the working database still has no user tables;
  freeze         -- both gateways are stopped and neither database has
                    active/transactional sessions; data may already exist
                    (used before a target dump during rollback);
  terminate-idle -- re-run the final guard, then terminate only idle sessions
                    in the working database (`$POSTGRES_DB`).

The preflight database is always addressed by its literal name; it is never
confused with `$POSTGRES_DB`.

Usage:
    python3 deploy/hermes/preflight_guard.py preflight
    python3 deploy/hermes/preflight_guard.py final
    python3 deploy/hermes/preflight_guard.py freeze
    python3 deploy/hermes/preflight_guard.py terminate-idle

Exit codes: 0 = guard satisfied, 1 = unsafe state, 2 = usage/runtime error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

PREFLIGHT_DB = "webaccess_preflight"
SYSTEM_DBS = {"postgres", "template0", "template1"}
NON_IDLE_STATES = {"active", "idle in transaction", "idle in transaction (aborted)"}

SESSION_SQL = (
    "select coalesce(state, 'unknown') || '=' || count(*) "
    "from pg_stat_activity where datname = current_database() "
    "and pid <> pg_backend_pid() group by state order by 1"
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
    output = run(
        compose_command(root, "ps", "-q", "--status", "running", service),
        check=False,
    )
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
    return {state: count for state, count in counts.items() if state in NON_IDLE_STATES and count}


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
    """Pure writer-freeze decision for a populated database (rollback dump)."""
    problems: list[str] = []
    for service in ("gateway", "gateway-preflight"):
        if running.get(service, False):
            problems.append(f"container {service} is still running")
    for database, counts in sessions.items():
        active = non_idle(counts)
        if active:
            problems.append(f"{database} has non-idle sessions: {active}")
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


def command_freeze(root: str) -> None:
    database = working_database(root)
    running = {
        "gateway": container_running(root, "gateway"),
        "gateway-preflight": container_running(root, "gateway-preflight"),
    }
    sessions = {
        database: parse_counts(psql(root, database, SESSION_SQL)),
        PREFLIGHT_DB: parse_counts(psql(root, PREFLIGHT_DB, SESSION_SQL)),
    }
    problems = freeze_problems(running, sessions)
    require(not problems, "; ".join(problems))
    print(f"freeze: OK (both gateways stopped, no non-idle sessions in {database}/{PREFLIGHT_DB})")


def command_terminate_idle(root: str) -> None:
    command_final(root)
    database = working_database(root)
    sql = (
        "select count(*) from ("
        "select pg_terminate_backend(pid) from pg_stat_activity "
        "where datname = current_database() and pid <> pg_backend_pid() "
        "and state = 'idle'"
        ") terminated"
    )
    terminated = psql(root, database, sql).strip()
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
