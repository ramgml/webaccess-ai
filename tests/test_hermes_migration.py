"""Static and fixture tests for the hermes-orenda migration guards.

These tests never read `.env`, never contact a production host and never run
Docker. External commands are replaced by stubs on a temporary PATH.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "hermes"
DNS_SCRIPT = DEPLOY / "check_dns_source.sh"
CADDY_SCRIPT = DEPLOY / "caddy_site.sh"
WAIT_SCRIPT = DEPLOY / "wait_target_health.sh"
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
    maintenance = (DEPLOY / "Caddyfile.webaccess.maintenance").read_text(encoding="utf-8")
    for text in (production, maintenance):
        assert text.count("# >>> webaccess-ai managed site >>>") == 1
        assert text.count("# <<< webaccess-ai managed site <<<") == 1
    assert "reverse_proxy 127.0.0.1:8000" in production
    assert 'respond "maintenance" 503' in maintenance
    assert "reverse_proxy" not in maintenance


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
    raw = (DEPLOY / "sql" / "snapshot.sql").read_text(encoding="utf-8")
    text = raw.lower()
    for table in ("alembic_version", "providers", "api_keys", "agent_tokens", "usage_log"):
        assert table in text
    # Only SQL statements matter; the header comment explains what is omitted.
    statements = "\n".join(
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("--")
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
        assert forbidden not in statements, forbidden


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
        module.check_snippet_shape(snippet, proxy=True, maintenance=False)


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
    assert text.index("RENAME TO gateway_pre_rollback") < text.index("### 6.4 DNS switch")
    # Reverse restore is still the default before a DNS switch.
    assert "### 6.6 Rollback до DNS switch" in text
    assert "RPO=smoke-only" in text
