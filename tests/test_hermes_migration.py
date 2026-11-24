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


def caddy_env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make_executable(bin_dir / "caddy", '#!/bin/sh\ncase "$1" in validate) test -s "$3" ;; esac\n')
    make_executable(bin_dir / "systemctl", "#!/bin/sh\nexit 0\n")
    make_executable(bin_dir / "cp", f'#!/bin/sh\nexec {shutil.which("cp")} "$@"\n')
    snippet = tmp_path / "snippet"
    snippet.write_text(
        "# >>> webaccess-ai managed site >>>\n"
        'search.example.test {\n\trespond "ok"\n}\n'
        "# <<< webaccess-ai managed site <<<\n",
        encoding="utf-8",
    )
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "WAI_ROOT": str(ROOT),
        "CADDYFILE": str(tmp_path / "Caddyfile"),
        "STATE_DIR": str(tmp_path / "state"),
        "SNIPPET": str(snippet),
        "CADDY_BIN": str(bin_dir / "caddy"),
        "SYSTEMCTL_BIN": str(bin_dir / "systemctl"),
    }


def prepare_caddy(tmp_path: Path, env: dict[str, str]) -> None:
    caddyfile = Path(env["CADDYFILE"])
    caddyfile.write_text(
        '# system Caddyfile\nother.example.test {\n\trespond "other"\n}\n',
        encoding="utf-8",
    )
    for command in ("prepare", "activate"):
        result = run_script(CADDY_SCRIPT, [command], env=env, cwd=tmp_path)
        assert result.returncode == 0, result.stderr


def test_caddy_prepare_activate_rollback_restores_baseline(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])
    assert "# >>> webaccess-ai managed site >>>" in caddyfile.read_text()

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert "managed site" not in text
    assert "other.example.test" in text


def test_caddy_activate_refuses_drift_since_baseline(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    caddyfile = Path(env["CADDYFILE"])
    caddyfile.write_text(
        '# system Caddyfile\nother.example.test {\n\trespond "other"\n}\n',
        encoding="utf-8",
    )
    result = run_script(CADDY_SCRIPT, ["prepare"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    with caddyfile.open("a", encoding="utf-8") as handle:
        handle.write('\nnew.example.test {\n\trespond "new"\n}\n')

    result = run_script(CADDY_SCRIPT, ["activate"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "drifted after prepare" in result.stderr


def test_caddy_rollback_uses_activation_record_not_current_candidate(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])

    # Simulate a regenerated/tampered candidate after activation. Rollback must
    # trust activated.sha256 and still restore the baseline, not the new file.
    candidate = Path(env["STATE_DIR"]) / "Caddyfile.candidate"
    candidate.write_text("# tampered candidate\n", encoding="utf-8")

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert "managed site" not in text
    assert "other.example.test" in text


def test_caddy_maintenance_then_rollback_keeps_neighbours(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert 'respond "maintenance" 503' in caddyfile.read_text()

    result = run_script(CADDY_SCRIPT, ["maintenance"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "already active" in result.stdout

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert "managed site" not in text
    assert "maintenance" not in text
    assert "other.example.test" in text


def test_caddy_rollback_removes_only_managed_block_on_neighbour_drift(tmp_path: Path) -> None:
    env = caddy_env(tmp_path)
    prepare_caddy(tmp_path, env)
    caddyfile = Path(env["CADDYFILE"])
    with caddyfile.open("a", encoding="utf-8") as handle:
        handle.write('\nnew.example.test {\n\trespond "new"\n}\n')

    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 1
    assert "neighbour routes changed" in result.stderr

    env["ALLOW_NEIGHBOR_DRIFT"] = "1"
    result = run_script(CADDY_SCRIPT, ["rollback"], env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    text = caddyfile.read_text()
    assert "managed site" not in text
    assert "new.example.test" in text
    assert "other.example.test" in text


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


def test_freeze_guard_allows_populated_database_but_no_writers() -> None:
    guard = load_guard()
    problems = guard.freeze_problems(
        {"gateway": False, "gateway-preflight": False},
        {"gateway": {"idle": 2}, "webaccess_preflight": {}},
    )
    assert problems == []


def test_freeze_guard_aborts_on_running_container_or_active_session() -> None:
    guard = load_guard()
    problems = guard.freeze_problems(
        {"gateway": False, "gateway-preflight": True},
        {"gateway": {"active": 1}, "webaccess_preflight": {}},
    )
    assert any("gateway-preflight" in item for item in problems)
    assert any("non-idle sessions" in item for item in problems)


def test_final_guard_refuses_system_database_names() -> None:
    guard = load_guard()
    with pytest.raises(guard.GuardError):
        guard.check_working_database_name("postgres")


def test_guard_uses_explicit_preflight_database_name() -> None:
    text = GUARD_SCRIPT.read_text(encoding="utf-8")
    assert 'PREFLIGHT_DB = "webaccess_preflight"' in text
    assert "terminate" in text.lower()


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


def test_runbook_contains_deterministic_paths_and_fail_fast_restore() -> None:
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
        "ALLOW_NEIGHBOR_DRIFT",
        "preflight_guard.py freeze",
        "webaccess_preflight",
        "RPO",
        "reverse dump/restore",
    ):
        assert needle in text, needle
