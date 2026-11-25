"""Static and fixture tests for the hermes-orenda migration guards.

These tests never read `.env`, never contact a production host and never run
Docker. External commands are replaced by stubs on a temporary PATH.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "hermes"
RUNBOOK = ROOT / "docs" / "migrations" / "2026-11-24-hermes-orenda.md"
DNS_SCRIPT = DEPLOY / "check_dns_source.sh"
CADDY_SCRIPT = DEPLOY / "caddy_site.sh"
WAIT_SCRIPT = DEPLOY / "wait_target_health.sh"
SWAP_SCRIPT = DEPLOY / "swap_source_db.sh"
COMPARE_SCRIPT = DEPLOY / "compare_preflight_snapshot.sh"
RECOVER_SCRIPT = DEPLOY / "recover_issuance_failure.sh"
ROLLFORWARD_FAILURE_SCRIPT = DEPLOY / "rollforward_failure.sh"
ENV_SCRIPT = DEPLOY / "check_target_env.py"
GUARD_SCRIPT = DEPLOY / "preflight_guard.py"


def make_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def link_tools(bin_dir: Path, *names: str) -> None:
    for name in names:
        target = shutil.which(name)
        if target:
            (bin_dir / name).symlink_to(target)


def run_script(
    script: Path, args: list[str], *, env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(script), *args],
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
    )


# --- DNS gate -----------------------------------------------------------------


def dns_env(tmp_path: Path, *, with_dig: bool, **extra: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    link_tools(bin_dir, "bash", "awk", "sort", "head", "grep", "cut", "cat", "curl")
    if with_dig:
        make_executable(bin_dir / "dig", '#!/bin/sh\necho "${STUB_DIG_IP:-185.221.23.231}"\n')
    make_executable(
        bin_dir / "getent",
        '#!/bin/sh\necho "185.221.23.231 STREAM stub.example"\necho "185.221.23.231 DGRAM"\n',
    )
    env = {
        "PATH": str(bin_dir),
        "SEARCH_DOMAIN": "search.example.test",
        "EXPECTED_SOURCE_IP": "185.221.23.231",
        "DNS_RESOLVERS": "1.1.1.1 8.8.8.8",
        "SKIP_HEALTH": "1",
    }
    env.update(extra)
    return env


def test_dns_gate_accepts_source_on_all_resolvers(tmp_path: Path) -> None:
    result = run_script(DNS_SCRIPT, [], env=dns_env(tmp_path, with_dig=True), cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "OK   [dig @1.1.1.1]" in result.stdout
    assert "gate: DNS is on the source host" in result.stdout


def test_dns_gate_rejects_target_answer(tmp_path: Path) -> None:
    env = dns_env(tmp_path, with_dig=True, STUB_DIG_IP="185.250.181.70")
    result = run_script(DNS_SCRIPT, [], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "expected 185.221.23.231" in result.stderr


def test_dns_gate_requires_two_resolvers(tmp_path: Path) -> None:
    env = dns_env(tmp_path, with_dig=True, DNS_RESOLVERS="1.1.1.1")
    result = run_script(DNS_SCRIPT, [], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "at least two resolvers" in result.stderr


def test_dns_gate_requires_dig_without_explicit_fixture_opt_in(tmp_path: Path) -> None:
    result = run_script(DNS_SCRIPT, [], env=dns_env(tmp_path, with_dig=False), cwd=tmp_path)
    assert result.returncode == 1
    assert "dig is unavailable" in result.stderr


def test_dns_gate_parses_getent_first_field_and_dedups(tmp_path: Path) -> None:
    env = dns_env(tmp_path, with_dig=False, DNS_ALLOW_GETENT="1")
    result = run_script(DNS_SCRIPT, [], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "OK   [getent ahostsv4]: 185.221.23.231" in result.stdout
    assert "STREAM" not in result.stdout


# --- Caddy activation / rollback ----------------------------------------------


BASE_CADDYFILE = '# system Caddyfile\nother.example.test {\n\trespond "other"\n}\n'
PRODUCTION_SNIPPET = (
    "# >>> webaccess-ai managed site >>>\n"
    'search.example.test {\n\trespond "ok"\n}\n'
    "# <<< webaccess-ai managed site <<<\n"
)


def caddy_env(
    tmp_path: Path,
    *,
    reload_ok: bool = True,
    snippet_body: str = PRODUCTION_SNIPPET,
) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    make_executable(
        bin_dir / "caddy",
        '#!/bin/sh\ncase "$1" in validate) test -s "$3" && ! grep -q INVALID "$3" ;; esac\n',
    )
    if reload_ok:
        make_executable(bin_dir / "systemctl", "#!/bin/sh\nexit 0\n")
    else:
        make_executable(
            bin_dir / "systemctl",
            '#!/bin/sh\n[ "$1" = reload ] && exit 1\nexit 0\n',
        )
    snippet = tmp_path / "snippet"
    snippet.write_text(snippet_body, encoding="utf-8")
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "WAI_ROOT": str(ROOT),
        "CADDYFILE": str(tmp_path / "Caddyfile"),
        "STATE_DIR": str(tmp_path / "state"),
        "SNIPPET": str(snippet),
        "CADDY_BIN": str(bin_dir / "caddy"),
        "SYSTEMCTL_BIN": str(bin_dir / "systemctl"),
    }


def write_system_caddyfile(env: dict[str, str], text: str = BASE_CADDYFILE) -> Path:
    caddyfile = Path(env["CADDYFILE"])
    caddyfile.write_text(text, encoding="utf-8")
    return caddyfile


def prepare_caddy(tmp_path: Path, env: dict[str, str]) -> None:
    write_system_caddyfile(env)
    for command in ("prepare", "activate"):
        result = run_script(CADDY_SCRIPT, [command], env=env, cwd=tmp_path)
        assert result.returncode == 0, result.stderr


def state_dir(env: dict[str, str]) -> Path:
    return Path(env["STATE_DIR"])


def assert_sha256sum_check(path: Path) -> None:
    result = subprocess.run(
        ["sha256sum", "-c", str(path)],
        text=True,
        capture_output=True,
        cwd=path.parent,
    )
    assert result.returncode == 0, result.stderr


def test_caddy_prepare_writes_sha256sum_compatible_sidecars(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    write_system_caddyfile(env)

    result = run_script(CADDY_SCRIPT, ["prepare"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr

    baseline = state_dir(env) / "Caddyfile.baseline"
    candidate = state_dir(env) / "Caddyfile.candidate"
    assert_sha256sum_check(Path(str(baseline) + ".sha256"))
    assert_sha256sum_check(Path(str(candidate) + ".sha256"))
    # The documented command is `sha256sum -c <sidecar>`, so the sidecar must be
    # a regular two-field sha256sum line, not a bare hash.
    assert len((Path(str(candidate) + ".sha256")).read_text().split()) == 2


def test_caddy_activate_records_verifiable_state(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)

    state = state_dir(env) / "state.sha256"
    kind = state_dir(env) / "state.kind"
    assert kind.read_text().strip() == "activated"
    assert_sha256sum_check(state)

    caddyfile = Path(env["CADDYFILE"])
    assert "# >>> webaccess-ai managed site >>>" in caddyfile.read_text()
    assert "other.example.test" in caddyfile.read_text()


def test_caddy_activate_refuses_drift_since_baseline(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    write_system_caddyfile(env)
    result = run_script(CADDY_SCRIPT, ["prepare"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    with Path(env["CADDYFILE"]).open("a", encoding="utf-8") as handle:
        handle.write('\nnew.example.test {\n\trespond "new"\n}\n')

    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "drifted from the baseline" in result.stderr


def test_caddy_activate_reload_failure_restores_previous_file(tmp_path: Path) -> None:
    env = caddy_env(tmp_path, reload_ok=False)
    caddyfile = write_system_caddyfile(env)
    assert run_script(CADDY_SCRIPT, ["prepare"], env=env, cwd=tmp_path).returncode == 0

    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "previous Caddyfile restored" in result.stderr
    assert caddyfile.read_text(encoding="utf-8") == BASE_CADDYFILE
    assert not (state_dir(env) / "state.kind").exists()


def test_caddy_validate_failure_does_not_install(tmp_path: Path) -> None:
    env = caddy_env(
        tmp_path,
        snippet_body=(
            "# >>> webaccess-ai managed site >>>\n"
            'search.example.test {\n\trespond "INVALID"\n}\n'
            "# <<< webaccess-ai managed site <<<\n"
        ),
    )
    caddyfile = write_system_caddyfile(env)

    result = run_script(CADDY_SCRIPT, ["prepare"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert caddyfile.read_text(encoding="utf-8") == BASE_CADDYFILE


def test_caddy_preserves_installed_owner_mode(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    caddyfile = write_system_caddyfile(env)
    caddyfile.chmod(0o640)
    prepare_caddy(tmp_path, env)
    assert stat.S_IMODE(caddyfile.stat().st_mode) == 0o640

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(caddyfile.stat().st_mode) == 0o640


def test_caddy_rejects_inline_secret_before_prepare(tmp_path: Path) -> None:
    env = caddy_env(
        tmp_path,
        snippet_body=(
            "# >>> webaccess-ai managed site >>>\n"
            "search.example.test {\n"
            '\trespond "ok"\n'
            "\theader X-Debug api_token = aaaaaaaaaaaaaaaaaaaa\n"
            "}\n"
            "# <<< webaccess-ai managed site <<<\n"
        ),
    )
    write_system_caddyfile(env)

    result = run_script(CADDY_SCRIPT, ["prepare"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "inline secret" in result.stderr
    assert not (state_dir(env) / "Caddyfile.baseline").exists()


def test_caddy_activated_maintenance_activated_keeps_neighbours(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert 'respond "maintenance" 503' in caddyfile.read_text()
    assert (state_dir(env) / "state.kind").read_text().strip() == "maintenance"

    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert 'respond "ok"' in text
    assert 'respond "maintenance" 503' not in text
    assert "other.example.test" in text
    assert text.count("# >>> webaccess-ai managed site >>>") == 1
    assert (state_dir(env) / "state.kind").read_text().strip() == "activated"
    assert_sha256sum_check(state_dir(env) / "state.sha256")


def test_caddy_activate_from_drifted_maintenance_keeps_new_neighbour(
    tmp_path: Path,
) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])

    assert run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path).returncode == 0
    with caddyfile.open("a", encoding="utf-8") as handle:
        handle.write('\nnew.example.test {\n\trespond "new"\n}\n')

    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert 'respond "ok"' in text
    assert 'respond "maintenance" 503' not in text
    assert "new.example.test" in text
    assert "other.example.test" in text
    assert (state_dir(env) / "state.kind").read_text().strip() == "activated"


def test_caddy_rollback_then_maintenance_rebuilds_from_live_file(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "managed site" not in caddyfile.read_text()

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert 'respond "maintenance" 503' in text
    assert "other.example.test" in text
    assert (state_dir(env) / "state.kind").read_text().strip() == "maintenance"


def test_caddy_maintenance_preserves_neighbour_routes(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])
    with caddyfile.open("a", encoding="utf-8") as handle:
        handle.write('\nnew.example.test {\n\trespond "new"\n}\n')

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert 'respond "maintenance" 503' in text
    assert "new.example.test" in text
    assert "other.example.test" in text


def test_caddy_rollback_removes_only_managed_block_on_neighbour_drift(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])
    with caddyfile.open("a", encoding="utf-8") as handle:
        handle.write('\nnew.example.test {\n\trespond "new"\n}\n')

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert "managed site" not in text
    assert "new.example.test" in text
    assert "other.example.test" in text

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "nothing to change" in result.stdout


# --- runtime secret gate ------------------------------------------------------


def write_env_fixture(
    tmp_path: Path, *, password: str = "fixture-strong-password"
) -> tuple[Path, Path]:
    env_file = tmp_path / "runtime.env"
    env_file.write_text(
        "FERNET_KEY=fixture-fernet-key-not-a-real-secret\n"
        f"ADMIN_PASSWORD={password}\n"
        f"POSTGRES_PASSWORD={password}\n"
        "CRAWL4AI_API_TOKEN=fixture-crawl-token\n",
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    searxng = tmp_path / "settings.yml"
    searxng.write_text('server:\n  secret_key: "fixture-searxng-not-default"\n', encoding="utf-8")
    searxng.chmod(0o600)
    return env_file, searxng


def env_gate_args(env_file: Path, searxng: Path) -> list[str]:
    return [
        "check",
        "--env-file",
        str(env_file),
        "--searxng-settings",
        str(searxng),
        "--owner",
        os.environ.get("USER", "root"),
    ]


def run_env_gate(args: list[str], **extra: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(extra)
    return subprocess.run(
        [sys.executable, str(ENV_SCRIPT), *args],
        text=True,
        capture_output=True,
        env=env,
    )


def test_env_gate_fingerprint_and_matching_check(tmp_path: Path) -> None:
    env_file, searxng = write_env_fixture(tmp_path)
    fingerprint = run_env_gate(["fingerprint", "--env-file", str(env_file)])
    assert fingerprint.returncode == 0, fingerprint.stderr
    value = fingerprint.stdout.strip()
    assert len(value) == 64

    result = run_env_gate(
        [*env_gate_args(env_file, searxng), "--expected-fernet-fingerprint", value]
    )
    assert result.returncode == 0, result.stderr


def test_env_gate_rejects_wrong_fingerprint(tmp_path: Path) -> None:
    env_file, searxng = write_env_fixture(tmp_path)
    result = run_env_gate(
        [*env_gate_args(env_file, searxng), "--expected-fernet-fingerprint", "0" * 64]
    )
    assert result.returncode == 1
    assert "fingerprint differs" in result.stderr


def test_env_gate_rejects_world_readable_file(tmp_path: Path) -> None:
    env_file, searxng = write_env_fixture(tmp_path)
    env_file.chmod(0o644)
    fingerprint = run_env_gate(["fingerprint", "--env-file", str(env_file)])
    value = fingerprint.stdout.strip()
    result = run_env_gate(
        [*env_gate_args(env_file, searxng), "--expected-fernet-fingerprint", value]
    )
    assert result.returncode == 1
    assert "expected one of" in result.stderr


def test_env_gate_rejects_default_password(tmp_path: Path) -> None:
    env_file, searxng = write_env_fixture(tmp_path, password="change-me")
    fingerprint = run_env_gate(["fingerprint", "--env-file", str(env_file)])
    result = run_env_gate(
        [
            *env_gate_args(env_file, searxng),
            "--expected-fernet-fingerprint",
            fingerprint.stdout.strip(),
        ]
    )
    assert result.returncode == 1
    assert "uses a default value" in result.stderr


def test_env_gate_dummy_is_not_allowed_in_production_mode(tmp_path: Path) -> None:
    env_file, searxng = write_env_fixture(tmp_path)
    result = run_env_gate(
        [*env_gate_args(env_file, searxng), "--dummy"],
        HERMES_TARGET_ENV_PRODUCTION="1",
    )
    assert result.returncode == 1
    assert "--dummy must not be used" in result.stderr


# --- preflight/final writer guard ---------------------------------------------


def load_guard():
    spec = importlib.util.spec_from_file_location("preflight_guard", GUARD_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_final_guard_accepts_stopped_empty_clean_state() -> None:
    guard = load_guard()
    problems = guard.final_problems(
        {"gateway": False, "gateway-preflight": False},
        {"gateway": {"idle": 3}, "webaccess_preflight": {}},
        {"gateway": 0, "webaccess_preflight": 20},
        "gateway",
    )
    assert problems == []


def test_final_guard_aborts_on_running_container_active_session_or_data() -> None:
    guard = load_guard()
    problems = guard.final_problems(
        {"gateway": True, "gateway-preflight": False},
        {"gateway": {"active": 1}, "webaccess_preflight": {}},
        {"gateway": 2, "webaccess_preflight": 0},
        "gateway",
    )
    assert any("still running" in item for item in problems)
    assert any("non-idle sessions" in item for item in problems)
    assert any("not empty" in item for item in problems)


def test_freeze_guard_aborts_on_any_remaining_client_session() -> None:
    guard = load_guard()
    problems = guard.freeze_problems(
        {"gateway": False, "gateway-preflight": False},
        {"gateway": {"idle": 2}, "webaccess_preflight": {}},
    )
    assert any("still has client sessions" in item for item in problems)


def test_freeze_guard_aborts_on_running_container_or_active_session() -> None:
    guard = load_guard()
    problems = guard.freeze_problems(
        {"gateway": False, "gateway-preflight": True},
        {"gateway": {"active": 1}, "webaccess_preflight": {}},
    )
    assert any("gateway-preflight" in item for item in problems)
    assert any("still has client sessions" in item for item in problems)


def test_non_idle_blocks_every_state_except_plain_idle() -> None:
    guard = load_guard()
    assert guard.non_idle({"idle": 5, "active": 1}) == {"active": 1}
    assert guard.non_idle({"idle in transaction": 1}) == {"idle in transaction": 1}
    assert guard.non_idle({"idle in transaction (aborted)": 1}) == {
        "idle in transaction (aborted)": 1
    }
    assert guard.non_idle({"idle": 3}) == {}


def test_container_running_fails_closed_on_compose_ps_error(monkeypatch) -> None:
    guard = load_guard()

    class Result:
        returncode = 1
        stdout = ""
        stderr = "docker compose ps failed"

    monkeypatch.setattr(guard.subprocess, "run", lambda *args, **kwargs: Result())
    with pytest.raises(guard.GuardError, match="command failed"):
        guard.container_running("/srv/webaccess-ai", "gateway")


def test_container_running_empty_success_means_stopped(monkeypatch) -> None:
    guard = load_guard()

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(guard.subprocess, "run", lambda *args, **kwargs: Result())
    assert guard.container_running("/srv/webaccess-ai", "gateway") is False

    Result.stdout = "container-id\n"
    assert guard.container_running("/srv/webaccess-ai", "gateway") is True


def test_command_freeze_terminates_idle_in_both_databases(monkeypatch) -> None:
    guard = load_guard()
    monkeypatch.setattr(guard, "working_database", lambda root: "gateway")
    monkeypatch.setattr(guard, "container_running", lambda root, service: False)
    terminated: list[str] = []
    monkeypatch.setattr(
        guard, "terminate_idle", lambda root, database: terminated.append(database) or 1
    )
    responses = {"gateway": ["idle=2", ""], "webaccess_preflight": ["idle=1", ""]}
    monkeypatch.setattr(guard, "psql", lambda root, database, sql: responses[database].pop(0))

    guard.command_freeze("/srv/webaccess-ai")

    assert terminated == ["gateway", "webaccess_preflight"]
    assert responses == {"gateway": [], "webaccess_preflight": []}


def test_command_freeze_aborts_on_non_idle_without_terminating(monkeypatch) -> None:
    guard = load_guard()
    monkeypatch.setattr(guard, "working_database", lambda root: "gateway")
    monkeypatch.setattr(guard, "container_running", lambda root, service: False)
    terminated: list[str] = []
    monkeypatch.setattr(
        guard, "terminate_idle", lambda root, database: terminated.append(database) or 1
    )
    monkeypatch.setattr(guard, "psql", lambda root, database, sql: "active=1")

    with pytest.raises(guard.GuardError, match="non-idle sessions"):
        guard.command_freeze("/srv/webaccess-ai")

    assert terminated == []


def test_command_freeze_aborts_when_idle_sessions_reappear(monkeypatch) -> None:
    guard = load_guard()
    monkeypatch.setattr(guard, "working_database", lambda root: "gateway")
    monkeypatch.setattr(guard, "container_running", lambda root, service: False)
    monkeypatch.setattr(guard, "terminate_idle", lambda root, database: 1)
    monkeypatch.setattr(guard, "psql", lambda root, database, sql: "idle=1")

    with pytest.raises(guard.GuardError, match="after idle termination"):
        guard.command_freeze("/srv/webaccess-ai")


def test_final_guard_refuses_system_database_names() -> None:
    guard = load_guard()
    with pytest.raises(guard.GuardError):
        guard.check_working_database_name("postgres")


def test_guard_uses_explicit_preflight_database_name() -> None:
    text = GUARD_SCRIPT.read_text(encoding="utf-8")
    assert 'PREFLIGHT_DB = "webaccess_preflight"' in text
    assert "terminate" in text.lower()


def test_guard_only_counts_client_backends() -> None:
    guard = load_guard()
    assert "backend_type = 'client backend'" in guard.SESSION_SQL
    assert "backend_type = 'client backend'" in GUARD_SCRIPT.read_text(encoding="utf-8")


# --- guard Compose profiles ---------------------------------------------------

SERVICE_PROFILES = {
    "postgres": "hermes",
    "searxng": "hermes",
    "crawl4ai": "hermes",
    "gateway": "production",
    "gateway-preflight": "preflight",
}


def service_block(text: str, service: str) -> str:
    match = re.search(rf"(?ms)^  {re.escape(service)}:\n(.*?)(?=^  \S|\Z)", text)
    assert match, f"service {service} not found"
    return match.group(1)


def docker_stub(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """PATH with a `docker` stub that enforces Compose profile semantics.

    The stub knows which profile defines each service and fails exactly like
    real `docker compose` ("no such service: <name>") when a command addresses
    a service whose profile was not passed with `--profile`.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    link_tools(bin_dir, "python3")
    log = tmp_path / "docker.log"
    body = f"""#!{sys.executable}
import os
import sys

args = sys.argv[1:]
with open(os.environ["DOCKER_LOG"], "a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\\n")

if not args or args[0] != "compose":
    print("unexpected docker invocation", file=sys.stderr)
    raise SystemExit(2)

profiles: set[str] = set()
rest: list[str] = []
index = 0
while index < len(args):
    item = args[index]
    if item == "--profile":
        profiles.add(args[index + 1])
        index += 2
    elif item in ("-f", "--project-directory", "--project-name"):
        index += 2
    else:
        rest.append(item)
        index += 1

rest = rest[1:]  # drop the "compose" subcommand name itself
service_profiles = {SERVICE_PROFILES!r}


def require(service: str) -> None:
    profile = service_profiles.get(service)
    if profile is None:
        print(f"unknown service: {{service}}", file=sys.stderr)
        raise SystemExit(2)
    if profile not in profiles:
        print(f"no such service: {{service}}", file=sys.stderr)
        raise SystemExit(1)


command = rest[0]
if command == "ps":
    require(rest[-1])
    raise SystemExit(0)
if command == "exec":
    require(rest[2])
    script = rest[5] if len(rest) > 5 else ""
    if "printf %s" in script:
        print("gateway")
    raise SystemExit(0)
print(f"unsupported compose command: {{command}}", file=sys.stderr)
raise SystemExit(2)
"""
    make_executable(bin_dir / "docker", body)
    env = {"PATH": str(bin_dir), "DOCKER_LOG": str(log)}
    return env, log


def test_compose_command_passes_guard_profiles_deterministically(monkeypatch) -> None:
    guard = load_guard()
    command = guard.compose_command(
        "/srv/webaccess-ai", "ps", "-q", "--status", "running", "gateway-preflight"
    )
    assert guard.GUARD_PROFILES == ("hermes", "production", "preflight")
    assert [command[i + 1] for i, item in enumerate(command) if item == "--profile"] == list(
        guard.GUARD_PROFILES
    )
    assert command.index("--profile") < command.index("ps")
    monkeypatch.setenv("COMPOSE_PROFILES", "builtin-caddy")
    assert (
        guard.compose_command(
            "/srv/webaccess-ai", "ps", "-q", "--status", "running", "gateway-preflight"
        )
        == command
    )


def test_docker_stub_reproduces_no_such_service_without_profiles(tmp_path) -> None:
    env, _ = docker_stub(tmp_path)
    result = subprocess.run(
        ["docker", "compose", "-f", "x", "ps", "-q", "--status", "running", "gateway-preflight"],
        text=True,
        capture_output=True,
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 1
    assert "no such service: gateway-preflight" in result.stderr


@pytest.mark.parametrize("phase", ["preflight", "final", "terminate-idle", "freeze"])
def test_guard_runs_without_ambient_compose_profiles(tmp_path, phase) -> None:
    env, log = docker_stub(tmp_path)
    assert "COMPOSE_PROFILES" not in env
    result = run_script(GUARD_SCRIPT, ["--root", "/srv/webaccess-ai", phase], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls
    for call in calls:
        for profile in ("hermes", "production", "preflight"):
            assert f"--profile {profile}" in call, call


def test_guard_profiles_cover_every_compose_service_profile() -> None:
    guard = load_guard()
    override = (DEPLOY / "docker-compose.hermes.yml").read_text(encoding="utf-8")
    for service, profile in SERVICE_PROFILES.items():
        assert f'profiles: ["{profile}"]' in service_block(override, service)
        assert profile in guard.GUARD_PROFILES


# --- target units, scripts and runbook guards ---------------------------------


def test_target_scripts_use_both_compose_files_and_project() -> None:
    common = (DEPLOY / "scripts" / "compose_common.sh").read_text(encoding="utf-8")
    assert "docker-compose.yml" in common
    assert "deploy/hermes/docker-compose.hermes.yml" in common
    assert "--project-name" in common
    assert "webaccess-ai-hermes" in common

    backup = (DEPLOY / "scripts" / "backup_postgres_target.sh").read_text(encoding="utf-8")
    assert "umask 077" in backup
    assert "install -d -m 0700" in backup
    assert 'test -s "$PARTIAL"' in backup
    assert "pg_restore -l" in backup
    assert 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB"' in backup
    assert 'mv "$PARTIAL" "$TARGET"' in backup

    warmup = (DEPLOY / "scripts" / "crawl4ai_warmup_target.sh").read_text(encoding="utf-8")
    assert "exec -T crawl4ai" in warmup
    assert "11235:11235" not in warmup
    assert "$CRAWL4AI_API_TOKEN" in warmup


def test_target_units_reference_target_scripts() -> None:
    systemd = DEPLOY / "systemd"
    for name in (
        "webaccess-ai-hermes-crawl4ai-warmup.service",
        "webaccess-ai-hermes-crawl4ai-warmup.timer",
        "webaccess-ai-hermes-crawl4ai-restart.service",
        "webaccess-ai-hermes-crawl4ai-restart.timer",
        "webaccess-ai-hermes-backup.service",
        "webaccess-ai-hermes-backup.timer",
    ):
        assert (systemd / name).is_file(), name
    service = (systemd / "webaccess-ai-hermes-backup.service").read_text(encoding="utf-8")
    assert "backup_postgres_target.sh" in service
    assert "WAI_BACKUP_DIR=/var/backups/webaccess-ai-hermes" in service


def test_caddy_snippets_have_managed_markers_and_expected_bodies() -> None:
    production = (DEPLOY / "Caddyfile.webaccess").read_text(encoding="utf-8")
    assert production.count("# >>> webaccess-ai managed site >>>") == 1
    assert production.count("# <<< webaccess-ai managed site <<<") == 1
    assert "reverse_proxy 127.0.0.1:8000" in production
    # Maintenance is derived from the saved production block, so a separate
    # snippet would be a second source of truth for the same state.
    assert not (DEPLOY / "Caddyfile.webaccess.maintenance").exists()


def test_wait_target_health_uses_bounded_curl_and_succeeds(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_file = tmp_path / "curl.args"
    make_executable(
        bin_dir / "curl",
        f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{args_file}"\nexit 0\n',
    )
    make_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HEALTH_MAX_ATTEMPTS": "2",
        "HEALTH_INTERVAL": "0",
    }

    result = run_script(WAIT_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert "target health: OK" in result.stdout
    args = args_file.read_text()
    assert "--connect-timeout" in args
    assert "--max-time" in args
    assert "--resolve" in args


def test_wait_target_health_fails_closed_and_tells_operator_to_rollback(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_file = tmp_path / "curl.args"
    make_executable(
        bin_dir / "curl",
        f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{args_file}"\nexit 7\n',
    )
    make_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HEALTH_MAX_ATTEMPTS": "3",
        "HEALTH_INTERVAL": "0",
    }

    result = run_script(WAIT_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "not ready after 3 attempts" in result.stderr
    assert "roll back the Caddy candidate first" in result.stderr
    assert len(args_file.read_text().splitlines()) == 3 * 8


def test_snapshot_sql_is_read_only_and_has_no_secrets() -> None:
    expected_tables = {
        "snapshot.sql": ("alembic_version", "providers", "api_keys", "agent_tokens", "usage_log"),
        "snapshot_schema.sql": (
            "information_schema",
            "pg_indexes",
            "pg_constraint",
            "alembic_version",
        ),
        "snapshot_invariants.sql": ("alembic_version", "orphan_api_keys", "empty_key_mask"),
    }
    for name, tables in expected_tables.items():
        raw = (DEPLOY / "sql" / name).read_text(encoding="utf-8")
        text = raw.lower()
        for table in tables:
            assert table in text, (name, table)
        # Only SQL statements matter; the header comment explains what is omitted.
        statements = "\n".join(
            line
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("--")
        )
        for forbidden in (
            "insert ",
            "update ",
            "delete ",
            "drop ",
            "alter ",
            "create ",
            "truncate ",
            "copy ",
            "query",
            "token_hash",
            "key_encrypted",
        ):
            assert forbidden not in statements, (name, forbidden)


def test_check_config_rejects_inline_secret_in_snippet(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("check_config", DEPLOY / "check_config.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    snippet = tmp_path / "Caddyfile.secret"
    snippet.write_text(
        "# >>> webaccess-ai managed site >>>\n"
        "search-ai-1859.duckdns.org {\n"
        "\treverse_proxy 127.0.0.1:8000\n"
        "\theader X-Debug api_token = aaaaaaaaaaaaaaaaaaaa\n"
        "}\n"
        "# <<< webaccess-ai managed site <<<\n",
        encoding="utf-8",
    )
    with pytest.raises(module.CheckError, match="inline secret"):
        module.check_snippet_shape(snippet, proxy=True)


CUSTOM_TLS_SNIPPET = (
    "# >>> webaccess-ai managed site >>>\n"
    "search.example.test {\n"
    "\ttls {\n"
    "\t\tdns cloudflare {env.CF_API_TOKEN}\n"
    "\t}\n"
    "\treverse_proxy 127.0.0.1:8000\n"
    "}\n"
    "# <<< webaccess-ai managed site <<<\n"
)


def test_caddy_default_tls_mode_is_acme(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)

    assert (state_dir(env) / "state.tls").read_text().strip() == "acme"
    assert_sha256sum_check(state_dir(env) / "Caddyfile.production.sha256")


def test_caddy_custom_tls_survives_maintenance_and_reactivation(tmp_path: Path) -> None:
    env = caddy_env(tmp_path, snippet_body=CUSTOM_TLS_SNIPPET)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])
    state = state_dir(env)

    assert (state / "state.tls").read_text().strip() == "custom"
    assert "dns cloudflare {env.CF_API_TOKEN}" in caddyfile.read_text()
    result = run_script(CADDY_SCRIPT, ["check-production"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "tls=custom" in result.stdout

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert "dns cloudflare {env.CF_API_TOKEN}" in text
    assert 'respond "maintenance" 503' in text
    assert "reverse_proxy" not in text
    assert (state / "state.kind").read_text().strip() == "maintenance"
    assert run_script(CADDY_SCRIPT, ["check-production"], env=env, cwd=tmp_path).returncode == 0

    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert "dns cloudflare {env.CF_API_TOKEN}" in text
    assert "reverse_proxy 127.0.0.1:8000" in text
    assert 'respond "maintenance" 503' not in text
    assert (state / "state.kind").read_text().strip() == "activated"
    assert run_script(CADDY_SCRIPT, ["check-production"], env=env, cwd=tmp_path).returncode == 0


def test_caddy_check_production_rejects_tls_mode_mismatch(tmp_path: Path) -> None:
    env = caddy_env(tmp_path, snippet_body=CUSTOM_TLS_SNIPPET)
    prepare_caddy(tmp_path, env)
    (state_dir(env) / "state.tls").write_text("acme\n", encoding="utf-8")

    result = run_script(CADDY_SCRIPT, ["check-production"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "TLS mode mismatch" in result.stderr


def test_caddy_check_production_rejects_tampered_saved_block(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    with (state_dir(env) / "Caddyfile.production").open("a", encoding="utf-8") as handle:
        handle.write("# tampered\n")

    result = run_script(CADDY_SCRIPT, ["check-production"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "does not match Caddyfile.production.sha256" in result.stderr


def test_caddy_maintenance_requires_saved_production_block(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    (state_dir(env) / "Caddyfile.production").unlink()

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "missing or empty file" in result.stderr


def test_caddy_tls_failure_blocks_maintenance_until_new_prepare(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    failure_env = dict(env, TLS_FAILURE="1")

    result = run_script(CADDY_SCRIPT, ["rollback"], env=failure_env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert (state_dir(env) / "state.tls_failed").is_file()

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "issuance failure" in result.stderr
    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "TLS/issuance failure" in result.stderr

    result = run_script(CADDY_SCRIPT, ["prepare"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert not (state_dir(env) / "state.tls_failed").exists()
    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr


def swap_env(
    tmp_path: Path,
    *,
    fail_second: bool = False,
    sessions: str = "",
    previous_exists: bool = False,
) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbdir = tmp_path / "db"
    (dbdir / "webaccess").mkdir(parents=True)
    (dbdir / "webaccess_rollback").mkdir()
    if previous_exists:
        (dbdir / "gateway_pre_rollback").mkdir()
    log = tmp_path / "docker.log"
    sessions_file = tmp_path / "sessions"
    if sessions:
        sessions_file.write_text(sessions, encoding="utf-8")
    fail = "1" if fail_second else "0"
    stub = rf'''#!/bin/sh
printf '%s\n' "$*" >> "{log}"
dbdir="{dbdir}"
case "$*" in *pg_isready*) exit 0;; esac
cmd=
for a in "$@"; do
  case "$a" in ps|exec) cmd="$a"; break;; esac
done
case "$cmd" in
ps) printf 'postgres-id\n'; exit 0;;
exec)
  sql=; db=
  for a in "$@"; do db=$sql; sql=$a; done
  case "$sql" in
    *'$POSTGRES_DB'*) printf 'webaccess'; exit 0;;
  esac
  case "$sql" in
    *'from pg_database'*)
      name=$(printf '%s' "$sql" | sed -n "s/.*datname = '\([^']*\)'.*/\1/p")
      [ -d "$dbdir/$name" ] && printf '1\n'
      exit 0;;
    *pg_terminate_backend*)
      n=0
      if [ -f "{sessions_file}" ]; then
        n=$(wc -l < "{sessions_file}")
        rm -f "{sessions_file}"
      fi
      printf '%s\n' "$n"; exit 0;;
    *'from pg_stat_activity'*)
      [ -f "{sessions_file}" ] && cat "{sessions_file}"
      exit 0;;
    *information_schema.tables*) printf '7\n'; exit 0;;
    *version_num*) printf '0005\n'; exit 0;;
    *'ALTER DATABASE'*)
      pair=$(printf '%s' "$sql" | sed -n \
        's/^ALTER DATABASE "\([^"]*\)" RENAME TO "\([^"]*\)"$/\1 \2/p')
      set -- $pair
      a=$1; b=$2
      if [ "$a" = "gateway_pre_rollback" ] && [ "$b" = "webaccess" ]; then
        mv "$dbdir/$a" "$dbdir/$b"; exit 0
      fi
      if [ "$a" = "webaccess" ] && [ "$b" = "gateway_pre_rollback" ]; then
        mv "$dbdir/$a" "$dbdir/$b"; exit 0
      fi
      if [ "$a" = "webaccess_rollback" ] && [ "$b" = "webaccess" ]; then
        if [ "{fail}" = "1" ]; then exit 1; fi
        mv "$dbdir/$a" "$dbdir/$b"; exit 0
      fi
      exit 1;;
  esac
  exit 1;;
esac
exit 1
'''
    make_executable(bin_dir / "docker", stub)
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "WAI_ROOT": str(tmp_path),
        "STUB_DBDIR": str(dbdir),
        "STUB_LOG": str(log),
        "STUB_SESSIONS": str(sessions_file),
    }


def test_swap_source_db_renames_working_and_keeps_safety_copy(tmp_path: Path) -> None:
    env = swap_env(tmp_path)

    result = run_script(SWAP_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    dbdir = tmp_path / "db"
    assert (dbdir / "webaccess").is_dir()
    assert (dbdir / "gateway_pre_rollback").is_dir()
    assert not (dbdir / "webaccess_rollback").exists()
    assert "swapped:" in result.stdout
    log = (tmp_path / "docker.log").read_text()
    assert 'ALTER DATABASE "webaccess" RENAME TO "gateway_pre_rollback"' in log
    assert 'ALTER DATABASE "webaccess_rollback" RENAME TO "webaccess"' in log


def test_swap_source_db_second_rename_failure_compensates(tmp_path: Path) -> None:
    env = swap_env(tmp_path, fail_second=True)

    result = run_script(SWAP_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "second rename failed" in result.stderr
    assert "restored to webaccess" in result.stderr
    dbdir = tmp_path / "db"
    assert (dbdir / "webaccess").is_dir()
    assert not (dbdir / "gateway_pre_rollback").exists()
    assert (dbdir / "webaccess_rollback").is_dir()


def test_swap_source_db_rejects_conflicting_safety_copy(tmp_path: Path) -> None:
    env = swap_env(tmp_path, previous_exists=True)

    result = run_script(SWAP_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "conflicting gateway_pre_rollback" in result.stderr


def test_swap_source_db_rejects_non_idle_sessions(tmp_path: Path) -> None:
    env = swap_env(tmp_path, sessions="active=1\n")

    result = run_script(SWAP_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "non-idle sessions" in result.stderr


def test_swap_source_db_terminates_only_idle_sessions(tmp_path: Path) -> None:
    env = swap_env(tmp_path, sessions="idle=2\n")

    result = run_script(SWAP_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    log = (tmp_path / "docker.log").read_text()
    assert "pg_terminate_backend" in log


INVARIANTS = (
    "alembic_rows|1\n"
    "alembic_version|0005\n"
    "orphan_api_keys|0\n"
    "orphan_usage_provider|0\n"
    "orphan_usage_token|0\n"
    "empty_key_mask|0\n"
    "duplicate_provider_type|0\n"
)


def write_compare_inputs(tmp_path: Path, **overrides: str) -> dict[str, Path]:
    defaults = {
        "before": "row|1\n",
        "after": "row|1\n",
        "restored": "row|1\n",
        "schema_before": "table|providers\n",
        "schema_after": "table|providers\n",
        "schema_restored": "table|providers\n",
        "invariants": INVARIANTS,
    }
    defaults.update(overrides)
    paths: dict[str, Path] = {}
    for name, content in defaults.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        paths[name] = path
    return paths


def run_compare(paths: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(COMPARE_SCRIPT),
            "--before",
            str(paths["before"]),
            "--after",
            str(paths["after"]),
            "--restored",
            str(paths["restored"]),
            "--schema-before",
            str(paths["schema_before"]),
            "--schema-after",
            str(paths["schema_after"]),
            "--schema-restored",
            str(paths["schema_restored"]),
            "--invariants",
            str(paths["invariants"]),
        ],
        text=True,
        capture_output=True,
    )


def test_compare_preflight_snapshot_exact_when_source_is_stable(tmp_path: Path) -> None:
    result = run_compare(write_compare_inputs(tmp_path))

    assert result.returncode == 0, result.stderr
    assert "compare: exact" in result.stdout


def test_compare_preflight_snapshot_skips_logical_diff_when_source_changes(
    tmp_path: Path,
) -> None:
    paths = write_compare_inputs(tmp_path, after="row|2\n", restored="row|9\n")

    result = run_compare(paths)

    assert result.returncode == 0, result.stderr
    assert "schema+invariants" in result.stdout


def test_compare_preflight_snapshot_rejects_logical_mismatch_when_stable(
    tmp_path: Path,
) -> None:
    paths = write_compare_inputs(tmp_path, restored="row|2\n")

    result = run_compare(paths)

    assert result.returncode == 1
    assert "logical snapshot differs" in result.stderr


def test_compare_preflight_snapshot_rejects_schema_change_during_dump(
    tmp_path: Path,
) -> None:
    paths = write_compare_inputs(tmp_path, schema_after="table|api_keys\n")

    result = run_compare(paths)

    assert result.returncode == 1
    assert "source schema changed" in result.stderr


def test_compare_preflight_snapshot_rejects_failed_invariant(tmp_path: Path) -> None:
    paths = write_compare_inputs(
        tmp_path, invariants=INVARIANTS.replace("orphan_api_keys|0", "orphan_api_keys|1")
    )

    result = run_compare(paths)

    assert result.returncode == 1
    assert "invariant not satisfied" in result.stderr


def test_compare_preflight_snapshot_requires_all_host_local_inputs(tmp_path: Path) -> None:
    paths = write_compare_inputs(tmp_path)
    paths["before"].unlink()

    result = run_compare(paths)

    assert result.returncode == 1
    assert "missing or empty input" in result.stderr


def test_runbook_commands_and_state_order_match_scripts() -> None:
    text = (ROOT / "docs" / "migrations" / "2026-11-24-hermes-orenda.md").read_text(
        encoding="utf-8"
    )
    for needle in (
        "host: hermes-orenda",
        "FINAL_DUMP=",
        'test -s "$FINAL_DUMP"',
        "sha256sum -c",
        "pg_restore -l",
        "--single-transaction --exit-on-error",
        "preflight_guard.py freeze",
        "webaccess_preflight",
        "RPO",
        "timeout 180 deploy/hermes/wait_target_health.sh",
        "sha256sum -c /root/webaccess-migration/state.sha256",
        "target-pre-rollback.snapshot",
        "RPO_MODE",
        "awk '{print $1}'",
        "CONFIRM_DROP_FAILED_CUTOVER",
        "swap_source_db.sh",
        "/root/webaccess-rollback/snapshot.sql",
        "compare_preflight_snapshot.sh",
        "recover_issuance_failure.sh",
        "rollforward_failure.sh",
        "Caddyfile.production",
        "state.tls",
        "check-production",
        "TLS_FAILURE=1",
    ):
        assert needle in text, needle

    # The old unbounded curl loop and the drift escape hatch are gone.
    assert "until curl" not in text
    assert "ALLOW_NEIGHBOR_DRIFT" not in text

    # Maintenance 503 happens before the rollback dump.
    assert text.index("deploy/hermes/caddy_site.sh maintenance") < text.index(
        "ROLLBACK_DUMP=/root/webaccess-migration/rollback.dump"
    )
    # Reverse restore and the DB swap happen before the DNS switch section.
    assert text.index("### 6.3 Reverse restore") < text.index("### 6.4 DNS switch")
    assert text.index("swap_source_db.sh") < text.index("### 6.4 DNS switch")
    # Maintenance must fail closed on a non-503 answer.
    maintenance_section = text[
        text.index("### 6.2 Target maintenance") : text.index("### 6.3 Reverse restore")
    ]
    assert 'test "$status" = 503' in maintenance_section
    assert "healthz || true" not in text
    # The issuance-failure path never re-adds the HTTPS hostname and never
    # runs a fail-fast rollback before the guarded cleanup.
    scenario_b = text[text.index("#### Сценарий B") : text.index("#### Проверка DNS")]
    assert "recover_issuance_failure.sh cleanup" in scenario_b
    assert "TLS_FAILURE=1 deploy/hermes/caddy_site.sh rollback" not in scenario_b
    assert "после issuance failure" in scenario_b
    # Reverse restore is still the default before a DNS switch.
    assert "### 6.6 Rollback до DNS switch" in text
    assert "RPO=smoke-only" in text


# --- Runbook rehearsals -------------------------------------------------------


def runbook_section(start: str, end: str) -> str:
    text = RUNBOOK.read_text(encoding="utf-8")
    return text[text.index(start) : text.index(end)]


def runbook_bash_blocks(section: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)```", section, re.S)


def runbook_block(section: str, *, host: str) -> str:
    for block in runbook_bash_blocks(section):
        if block.startswith(f"# host: {host}\n"):
            return block
    raise AssertionError(f"no bash block for host {host}")


def run_runbook_block(block: str, *, env: dict[str, str], cwd: Path):
    return subprocess.run(
        ["bash", "-c", block],
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
    )


def writer_check_env(
    tmp_path: Path,
    *,
    ps_rc: int = 0,
    ps_output: str = "",
    timer_states: dict[str, tuple[int, str]] | None = None,
) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make_executable(
        bin_dir / "docker",
        '#!/bin/sh\nprintf \'%s\\n\' "$STUB_PS_OUTPUT"\nexit "$STUB_PS_RC"\n',
    )
    timer_dir = tmp_path / "timers"
    timer_dir.mkdir()
    for timer, (rc, state) in (timer_states or {}).items():
        (timer_dir / timer).write_text(f"{rc} {state}\n", encoding="utf-8")
    make_executable(
        bin_dir / "systemctl",
        f'''#!/bin/sh
timer="$2"
[ -f "{timer_dir}/$timer" ] || {{ echo unknown; exit 4; }}
line="$(cat "{timer_dir}/$timer")"
printf '%s\\n' "${{line#* }}"
exit "${{line%% *}}"
''',
    )
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STUB_PS_RC": str(ps_rc),
        "STUB_PS_OUTPUT": ps_output,
    }


INACTIVE_TIMERS = {
    "webaccess-crawl4ai-warmup.timer": (3, "inactive"),
    "webaccess-crawl4ai-restart.timer": (3, "inactive"),
}


def test_runbook_source_closed_check_accepts_stopped_source(tmp_path: Path) -> None:
    block = runbook_block(runbook_section("#### 6.5.1", "#### 6.5.2"), host="code-factory")
    env = writer_check_env(tmp_path, timer_states=INACTIVE_TIMERS)

    result = run_runbook_block(block, env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert "timers inactive" in result.stdout


def test_runbook_source_closed_check_blocks_running_writer(tmp_path: Path) -> None:
    block = runbook_block(runbook_section("#### 6.5.1", "#### 6.5.2"), host="code-factory")
    env = writer_check_env(tmp_path, ps_output="gateway", timer_states=INACTIVE_TIMERS)

    result = run_runbook_block(block, env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "source writer is running: gateway" in result.stdout


def test_runbook_source_closed_check_blocks_compose_error(tmp_path: Path) -> None:
    block = runbook_block(runbook_section("#### 6.5.1", "#### 6.5.2"), host="code-factory")
    env = writer_check_env(tmp_path, ps_rc=1, timer_states=INACTIVE_TIMERS)

    result = run_runbook_block(block, env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "refusing to assume the source is closed" in result.stdout


def test_runbook_source_closed_check_blocks_active_timer(tmp_path: Path) -> None:
    block = runbook_block(runbook_section("#### 6.5.1", "#### 6.5.2"), host="code-factory")
    timers = dict(INACTIVE_TIMERS)
    timers["webaccess-crawl4ai-restart.timer"] = (0, "active")
    env = writer_check_env(tmp_path, timer_states=timers)

    result = run_runbook_block(block, env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "is active" in result.stdout


def test_runbook_source_closed_check_blocks_unknown_timer_state(tmp_path: Path) -> None:
    block = runbook_block(runbook_section("#### 6.5.1", "#### 6.5.2"), host="code-factory")
    timers = dict(INACTIVE_TIMERS)
    timers["webaccess-crawl4ai-warmup.timer"] = (3, "unknown")
    env = writer_check_env(tmp_path, timer_states=timers)

    result = run_runbook_block(block, env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "expected inactive" in result.stdout


def test_runbook_source_closed_check_blocks_systemctl_error(tmp_path: Path) -> None:
    block = runbook_block(runbook_section("#### 6.5.1", "#### 6.5.2"), host="code-factory")
    timers = dict(INACTIVE_TIMERS)
    timers["webaccess-crawl4ai-warmup.timer"] = (4, "")
    env = writer_check_env(tmp_path, timer_states=timers)

    result = run_runbook_block(block, env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "cannot determine" in result.stdout


def test_runbook_compose_blocks_define_compose_in_same_shell() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")
    for index, block in enumerate(runbook_bash_blocks(text)):
        if '"${COMPOSE[@]}"' not in block:
            continue
        assert "COMPOSE=(docker compose" in block, (
            f"runbook bash block #{index} uses ${{COMPOSE[@]}} without defining "
            "COMPOSE in the same shell; set -u would abort it"
        )


def test_runbook_issuance_failure_recovery_order() -> None:
    recovery = runbook_section("#### Recovery после issuance failure", "#### Проверка DNS")
    assert "recover_issuance_failure.sh cleanup" in recovery
    assert "recover_issuance_failure.sh target" in recovery
    assert "recover_issuance_failure.sh source" in recovery
    assert "6.2 **без** maintenance" in recovery
    # Reverse restore and the DNS decision are ordered, not DNS-first.
    assert recovery.index("6.3 reverse restore") < recovery.index(
        "**Только теперь** владелец возвращает A-запись"
    )
    assert "DNS switch не\nвыполняется вообще" in recovery
    assert "RPO_MODE=smoke-only" in recovery

    scenario_a = runbook_section("#### Сценарий A", "#### Сценарий B")
    scenario_b = runbook_section("#### Сценарий B", "#### Recovery после issuance failure")
    # Both handlers run one guarded cleanup, not a fail-fast rollback plus a
    # separate recovery command.
    for label, section in (("A", scenario_a), ("B", scenario_b)):
        handler = next(
            block for block in runbook_bash_blocks(section) if "wait_target_health.sh || {" in block
        )
        assert "recover_issuance_failure.sh cleanup" in handler, label
        assert "TLS_FAILURE=1" not in handler, label
        assert "stop gateway" not in handler, label
        assert "recover_issuance_failure.sh stop" not in handler, label
    assert "do not switch it" in scenario_a

    # 6.2 skips maintenance when the issuance failure marker is present.
    frozen = runbook_section("### 6.2 Target maintenance", "### 6.3 Reverse restore")
    assert "if [[ -e /root/webaccess-migration/state.tls_failed ]]; then" in frozen
    assert "recover_issuance_failure.sh cleanup" in frozen
    assert "TLS_FAILURE=1 deploy/hermes/caddy_site.sh rollback" not in frozen
    assert "test ! -e /root/webaccess-migration/state.tls_failed || {" not in frozen
    # 6.3/6.4 gate the restore and the DNS decision on the marker.
    reverse = runbook_section("### 6.3 Reverse restore", "### 6.4 DNS switch")
    assert "recover_issuance_failure.sh target" in reverse
    dns_switch = runbook_section("### 6.4 DNS switch", "### 6.5 Roll-forward")
    assert "recover_issuance_failure.sh source" in dns_switch
    assert "переключение пропускается" in dns_switch

    # 6.5.3 never depends on COMPOSE from 6.5.2.
    roll_forward = runbook_section("#### 6.5.3", "### 6.6")
    assert "rollforward_failure.sh" in roll_forward
    assert '"${COMPOSE[@]}"' not in roll_forward
    assert "on failure" not in roll_forward  # no stale English stub left behind


# --- Issuance-failure recovery guard -----------------------------------------


BEGIN_MARK = "# >>> webaccess-ai managed site >>>"
END_MARK = "# <<< webaccess-ai managed site <<<"


def recover_env(
    tmp_path: Path,
    *,
    tls_failed: bool = True,
    managed_block: bool = False,
    running: str = "",
    ps_rc: int = 0,
    stop_rc: int = 0,
    rollback_rc: int = 0,
    remove_block: bool = True,
) -> dict[str, str]:
    log = tmp_path / "ops.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make_executable(
        bin_dir / "docker",
        f'''#!/bin/sh
printf 'docker %s\\n' "$*" >> "{log}"
case "$*" in
  *--services*) printf '%s\\n' "$STUB_RUNNING"; exit "$STUB_PS_RC";;
  *stop*) exit "$STUB_STOP_RC";;
esac
exit 0
''',
    )
    base = 'other.example.test {\n\trespond "other"\n}\n'
    block = f'{BEGIN_MARK}\nsearch.example.test {{\n\trespond "ok"\n}}\n{END_MARK}\n'
    caddyfile = tmp_path / "Caddyfile"
    caddyfile.write_text(base + (block if managed_block else ""), encoding="utf-8")
    caddy_stub = make_executable(
        tmp_path / "caddy_site.sh",
        f'''#!/bin/sh
printf 'caddy %s\\n' "$1" >> "{log}"
if [ "$1" = rollback ]; then
  [ "$STUB_ROLLBACK_RC" = 0 ] || exit "$STUB_ROLLBACK_RC"
  if [ "$STUB_REMOVE_BLOCK" = 1 ]; then
    printf '%s\\n' "$STUB_CLEAN_CADDYFILE" > "$CADDYFILE"
  fi
fi
exit 0
''',
    )
    state = tmp_path / "state"
    state.mkdir()
    if tls_failed:
        (state / "state.tls_failed").write_text("2026-11-24T00:00:00Z\n", encoding="utf-8")
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "WAI_ROOT": str(tmp_path),
        "STATE_DIR": str(state),
        "CADDYFILE": str(caddyfile),
        "CADDY_SITE": str(caddy_stub),
        "STUB_RUNNING": running,
        "STUB_PS_RC": str(ps_rc),
        "STUB_STOP_RC": str(stop_rc),
        "STUB_ROLLBACK_RC": str(rollback_rc),
        "STUB_REMOVE_BLOCK": "1" if remove_block else "0",
        "STUB_CLEAN_CADDYFILE": base,
    }


def ops_log(tmp_path: Path) -> list[str]:
    return (tmp_path / "ops.log").read_text(encoding="utf-8").splitlines()


def stop_calls(log: list[str]) -> list[str]:
    return [line for line in log if line.startswith("docker ") and " stop " in line]


def write_rollback_artifacts(state: Path) -> None:
    for name, body in (
        ("rollback.dump", "dump\n"),
        ("target-pre-rollback.snapshot", "snapshot\n"),
    ):
        path = state / name
        path.write_text(body, encoding="utf-8")
        digest = subprocess.run(
            ["sha256sum", str(path)], text=True, capture_output=True, check=True
        ).stdout
        Path(str(path) + ".sha256").write_text(digest, encoding="utf-8")


def test_recover_gate_requires_marker(tmp_path: Path) -> None:
    env = recover_env(tmp_path, tls_failed=False)

    for mode in ("target", "source"):
        result = run_script(RECOVER_SCRIPT, [mode], env=env, cwd=tmp_path)
        assert result.returncode == 1
        assert "no issuance failure recorded" in result.stderr


def test_recover_gate_rejects_live_managed_block(tmp_path: Path) -> None:
    env = recover_env(tmp_path, managed_block=True)

    for mode in ("target", "source"):
        result = run_script(RECOVER_SCRIPT, [mode], env=env, cwd=tmp_path)
        assert result.returncode == 1
        assert "run deploy/hermes/recover_issuance_failure.sh cleanup first" in (result.stderr)


def test_cleanup_stops_gateways_even_when_rollback_fails(tmp_path: Path) -> None:
    env = recover_env(tmp_path, managed_block=True, remove_block=False, rollback_rc=1)

    result = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "cleanup incomplete" in result.stderr
    log = ops_log(tmp_path)
    assert len(stop_calls(log)) == 2
    assert any("rollback" in line for line in log if line.startswith("caddy "))
    # Writers are stopped first: a broken Caddy step cannot keep them running.
    gateway_stop = next(
        index
        for index, line in enumerate(log)
        if line.startswith("docker ")
        and " stop gateway" in line
        and "gateway-preflight" not in line
    )
    rollback = next(
        index for index, line in enumerate(log) if line.startswith("caddy ") and "rollback" in line
    )
    assert gateway_stop < rollback
    # The marker is still recorded, so a retry cannot re-add the hostname.
    assert (Path(env["STATE_DIR"]) / "state.tls_failed").is_file()


def test_cleanup_verifies_gateways_are_stopped(tmp_path: Path) -> None:
    env = recover_env(tmp_path, running="gateway-preflight")

    result = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "still running" in result.stderr
    assert len(stop_calls(ops_log(tmp_path))) == 2


def test_cleanup_fails_closed_on_compose_ps_error(tmp_path: Path) -> None:
    env = recover_env(tmp_path, ps_rc=1)

    result = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "cannot prove the gateways are stopped" in result.stderr
    log = ops_log(tmp_path)
    assert len(stop_calls(log)) == 2
    assert any("rollback" in line for line in log if line.startswith("caddy "))


def test_cleanup_accumulates_compose_stop_error(tmp_path: Path) -> None:
    env = recover_env(tmp_path, managed_block=True, stop_rc=1)

    result = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "cleanup incomplete" in result.stderr
    log = ops_log(tmp_path)
    # Both stops are attempted and the Caddy step still runs.
    assert len(stop_calls(log)) == 2
    assert any("rollback" in line for line in log if line.startswith("caddy "))

    # State itself is clean, so a retry with a working Compose succeeds.
    retry = dict(env, STUB_STOP_RC="0")
    result = run_script(RECOVER_SCRIPT, ["cleanup"], env=retry, cwd=tmp_path)
    assert result.returncode == 0, result.stderr


def test_cleanup_records_marker_when_rollback_fails(tmp_path: Path) -> None:
    env = recover_env(
        tmp_path, tls_failed=False, managed_block=True, remove_block=False, rollback_rc=1
    )

    result = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert (Path(env["STATE_DIR"]) / "state.tls_failed").is_file()
    # The missing marker does not stop the guarded cleanup from stopping both
    # gateways before it touches Caddy.
    assert len(stop_calls(ops_log(tmp_path))) == 2


def test_cleanup_stops_gateways_before_caddyfile_check(tmp_path: Path) -> None:
    env = recover_env(tmp_path)
    Path(env["CADDYFILE"]).unlink()

    result = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "missing or empty Caddyfile" in result.stderr
    log = ops_log(tmp_path)
    assert len(stop_calls(log)) == 2
    # The Caddy step is skipped, not run against a missing file.
    assert not any(line.startswith("caddy ") for line in log)
    assert (Path(env["STATE_DIR"]) / "state.tls_failed").is_file()


def test_cleanup_succeeds_and_is_idempotent(tmp_path: Path) -> None:
    env = recover_env(tmp_path, tls_failed=False, managed_block=True)
    caddyfile = Path(env["CADDYFILE"])

    first = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)
    assert first.returncode == 0, first.stderr
    assert "cleanup: OK" in first.stdout
    assert BEGIN_MARK not in caddyfile.read_text(encoding="utf-8")
    assert (Path(env["STATE_DIR"]) / "state.tls_failed").is_file()

    second = run_script(RECOVER_SCRIPT, ["cleanup"], env=env, cwd=tmp_path)
    assert second.returncode == 0, second.stderr
    rollbacks = [line for line in ops_log(tmp_path) if line == "caddy rollback"]
    assert len(rollbacks) == 2


def test_recover_target_requires_artifacts(tmp_path: Path) -> None:
    env = recover_env(tmp_path)

    result = run_script(RECOVER_SCRIPT, ["target"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "no rollback artifacts" in result.stderr


def test_recover_target_gate_before_dns_switch(tmp_path: Path) -> None:
    env = recover_env(tmp_path)
    write_rollback_artifacts(Path(env["STATE_DIR"]))

    result = run_script(RECOVER_SCRIPT, ["target"], env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert "DNS still points at the target" in result.stdout
    assert "only then let the owner switch DNS" in result.stdout
    assert "rpo=reverse-restore" in result.stdout


def test_recover_rejects_tampered_artifact(tmp_path: Path) -> None:
    env = recover_env(tmp_path)
    state = Path(env["STATE_DIR"])
    write_rollback_artifacts(state)
    (state / "rollback.dump").write_text("tampered\n", encoding="utf-8")

    result = run_script(RECOVER_SCRIPT, ["target"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "does not match its recorded hash" in result.stderr


def test_recover_source_mode_never_switches_dns(tmp_path: Path) -> None:
    env = recover_env(tmp_path)
    write_rollback_artifacts(Path(env["STATE_DIR"]))

    result = run_script(RECOVER_SCRIPT, ["source"], env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert "do not switch it again" in result.stdout


def test_recover_source_mode_requires_smoke_only_approval(tmp_path: Path) -> None:
    env = recover_env(tmp_path)

    result = run_script(RECOVER_SCRIPT, ["source"], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "RPO_MODE=smoke-only" in result.stderr

    approved = dict(env, RPO_MODE="smoke-only")
    result = run_script(RECOVER_SCRIPT, ["source"], env=approved, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert "rpo=smoke-only" in result.stdout


def test_recover_rejects_unknown_mode(tmp_path: Path) -> None:
    result = run_script(RECOVER_SCRIPT, ["bogus"], env=recover_env(tmp_path), cwd=tmp_path)

    assert result.returncode == 2
    assert "usage:" in result.stderr


# --- Roll-forward failure handler --------------------------------------------


def rollforward_env(
    tmp_path: Path,
    *,
    tls_failed: bool = False,
    maintenance_rc: int = 0,
    stop_rc: int = 0,
) -> dict[str, str]:
    log = tmp_path / "ops.log"
    state = tmp_path / "state"
    state.mkdir()
    (state / "state.kind").write_text("activated\n", encoding="utf-8")
    if tls_failed:
        (state / "state.tls_failed").write_text("2026-11-24T00:00:00Z\n", encoding="utf-8")
    caddyfile = tmp_path / "Caddyfile"
    caddyfile.write_text(
        'other.example.test {\n\trespond "other"\n}\n'
        f'{BEGIN_MARK}\nsearch.example.test {{\n\trespond "ok"\n}}\n{END_MARK}\n',
        encoding="utf-8",
    )
    caddy_stub = make_executable(
        tmp_path / "caddy_site.sh",
        f'''#!/bin/sh
printf 'caddy %s\\n' "$1" >> "{log}"
[ "$1" = maintenance ] && exit {maintenance_rc}
exit 0
''',
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make_executable(
        bin_dir / "docker",
        f'''#!/bin/sh
printf 'docker %s\\n' "$*" >> "{log}"
exit {stop_rc}
''',
    )
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "WAI_ROOT": str(tmp_path),
        "STATE_DIR": str(state),
        "CADDYFILE": str(caddyfile),
        "CADDY_SITE": str(caddy_stub),
    }


def test_rollforward_failure_sets_maintenance_before_stopping_gateway(
    tmp_path: Path,
) -> None:
    env = rollforward_env(tmp_path)

    result = run_script(ROLLFORWARD_FAILURE_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    log = (tmp_path / "ops.log").read_text(encoding="utf-8").splitlines()
    assert log[0] == "caddy maintenance"
    assert log.index("caddy maintenance") < log.index(
        next(line for line in log if line.startswith("docker ") and "stop gateway" in line)
    )
    assert "gateway stopped" in result.stdout


def test_rollforward_failure_uses_rollback_when_tls_failed(tmp_path: Path) -> None:
    env = rollforward_env(tmp_path, tls_failed=True)

    result = run_script(ROLLFORWARD_FAILURE_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    log = (tmp_path / "ops.log").read_text(encoding="utf-8")
    assert "caddy rollback" in log
    assert "caddy maintenance" not in log


def test_rollforward_failure_falls_back_and_still_stops_gateway(
    tmp_path: Path,
) -> None:
    env = rollforward_env(tmp_path, maintenance_rc=1)

    result = run_script(ROLLFORWARD_FAILURE_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 1
    log = (tmp_path / "ops.log").read_text(encoding="utf-8")
    assert "caddy rollback" in log
    assert "stop gateway" in log
    assert "stop gateway-preflight" in log
    assert "could not restore the safe state" in result.stderr


def test_rollforward_failure_reports_failed_stop(tmp_path: Path) -> None:
    env = rollforward_env(tmp_path, stop_rc=1)

    result = run_script(ROLLFORWARD_FAILURE_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "could not restore the safe state" in result.stderr


def test_rollforward_failure_requires_caddyfile(tmp_path: Path) -> None:
    env = rollforward_env(tmp_path)
    Path(env["CADDYFILE"]).unlink()

    result = run_script(ROLLFORWARD_FAILURE_SCRIPT, [], env=env, cwd=tmp_path)

    assert result.returncode == 1
    assert "missing or empty Caddyfile" in result.stderr
