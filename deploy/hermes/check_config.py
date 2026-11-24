#!/usr/bin/env python3
"""Validate the hermes-orenda target configuration without touching production.

Checks performed:
  * `docker compose config` succeeds for every supported target profile;
  * the bundled Caddy service is not part of any target profile;
  * images are frozen (no mutable tags, no implicit build for the gateway);
  * only the gateway publishes a loopback port (8000) and the preflight gateway
    publishes 8001; data services publish nothing;
  * Crawl4AI keeps its shared memory and all services have resource limits;
  * the project/network/volume names are isolated from other projects;
  * the production Caddy snippet is syntactically valid, when a validator is
    available locally.

No `.env` values are printed. When Docker Compose needs required variables for
interpolation, dummy values are supplied only if the variable is not already
set. The generated config is kept in memory and never written to the repo.

Usage:
    python3 deploy/hermes/check_config.py

Exit codes: 0 = OK, 1 = assertion failure, 2 = validator unavailable.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BASE_COMPOSE = ROOT / "docker-compose.yml"
TARGET_COMPOSE = ROOT / "deploy" / "hermes" / "docker-compose.hermes.yml"
CADDY_SNIPPET = ROOT / "deploy" / "hermes" / "Caddyfile.webaccess"
MAINTENANCE_SNIPPET = ROOT / "deploy" / "hermes" / "Caddyfile.webaccess.maintenance"

POSTGRES_DIGEST = "sha256:0cefaabd882e42bcb2a2f3dc56d3ce4770560ba62fd7f197f1a2e008fd5731ab"
SEARXNG_DIGEST = "sha256:64936ab0847aae6494d37edf688ce792b262e8467d48ad844c0bf3f899a45249"
CRAWL4AI_DIGEST = "sha256:0b05666882bfb67f45d559a5b827839c54127b74aedd723f8ab338a3571b5fc9"

INLINE_SECRET_RE = re.compile(
    r"BEGIN [A-Z ]*PRIVATE KEY|"
    r"(api[_-]?token|secret|password)\s*[:=]?\s*[A-Za-z0-9/+_-]{16,}",
    re.IGNORECASE,
)

EXPECTED_IMAGES = {
    "postgres": f"postgres@{POSTGRES_DIGEST}",
    "searxng": f"searxng/searxng@{SEARXNG_DIGEST}",
    "crawl4ai": f"unclecode/crawl4ai@{CRAWL4AI_DIGEST}",
    "gateway": "webaccess-ai-gateway:sha-49ecf9f",
    "gateway-preflight": "webaccess-ai-gateway:sha-49ecf9f",
}

EXPECTED_LIMITS_MB = {
    "postgres": 512,
    "searxng": 384,
    "crawl4ai": 2560,
    "gateway": 512,
    "gateway-preflight": 512,
}

CASES = {
    "hermes": {"services": {"postgres", "searxng", "crawl4ai"}},
    "production": {"services": {"postgres", "searxng", "crawl4ai", "gateway"}},
    "preflight": {"services": {"postgres", "searxng", "crawl4ai", "gateway-preflight"}},
}


class CheckError(AssertionError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckError(message)


def run_compose(profiles: list[str], *args: str) -> str:
    cmd = [
        "docker",
        "compose",
        "--project-directory",
        str(ROOT),
        "-f",
        str(BASE_COMPOSE),
        "-f",
        str(TARGET_COMPOSE),
    ]
    for profile in profiles:
        cmd.extend(["--profile", profile])
    cmd.extend(args)
    result = subprocess.run(cmd, text=True, capture_output=True)
    if result.returncode != 0:
        raise CheckError(f"docker compose failed for profiles {profiles}: {result.stderr.strip()}")
    return result.stdout


def load_case(profiles: list[str]) -> dict[str, Any]:
    raw = run_compose(profiles, "config", "--format", "json")
    return json.loads(raw)


def check_compose() -> None:
    require(BASE_COMPOSE.is_file(), f"missing {BASE_COMPOSE}")
    require(TARGET_COMPOSE.is_file(), f"missing {TARGET_COMPOSE}")
    require(shutil.which("docker") is not None, "docker is not available")

    os.environ.setdefault("POSTGRES_PASSWORD", "validation-only")
    os.environ.setdefault("CRAWL4AI_API_TOKEN", "validation-only")

    for case, expected in CASES.items():
        profiles = ["hermes"] if case == "hermes" else ["hermes", case]
        config = load_case(profiles)

        services = config.get("services", {})
        require(
            set(services) == expected["services"],
            f"{case}: unexpected service set {sorted(services)}",
        )
        require(
            "caddy" not in services,
            f"{case}: bundled caddy must not be part of a target profile",
        )
        require(
            config.get("name") == "webaccess-ai-hermes",
            f"{case}: project name is not isolated",
        )

        for name, service in services.items():
            require(
                service.get("image") == EXPECTED_IMAGES[name],
                f"{case}/{name}: image is not the audited reference",
            )
            require(
                "latest" not in str(service.get("image", "")),
                f"{case}/{name}: mutable latest tag is forbidden",
            )

            limits = service.get("deploy", {}).get("resources", {}).get("limits", {})
            memory = int(limits.get("memory", 0))
            require(
                memory == EXPECTED_LIMITS_MB[name] * 1024 * 1024,
                f"{case}/{name}: memory limit is missing or unexpected",
            )
            require(limits.get("cpus"), f"{case}/{name}: CPU limit is missing")

        require(
            "build" not in services.get("gateway", {}),
            "production gateway must not be rebuilt implicitly",
        )
        require(
            "build" not in services.get("gateway-preflight", {}),
            "preflight gateway must not be rebuilt implicitly",
        )
        for name in ("gateway", "gateway-preflight"):
            if name in services:
                require(
                    services[name].get("pull_policy") == "never",
                    f"{case}/{name}: local gateway must never be pulled",
                )

        ports = {name: service.get("ports") or [] for name, service in services.items()}
        for name in ("postgres", "searxng", "crawl4ai"):
            require(not ports[name], f"{case}/{name}: data service must not publish a port")

        if "gateway" in services:
            require(
                ports["gateway"]
                == [
                    {
                        "mode": "ingress",
                        "host_ip": "127.0.0.1",
                        "target": 8000,
                        "published": "8000",
                        "protocol": "tcp",
                    }
                ],
                "production gateway must publish exactly 127.0.0.1:8000",
            )
            require(
                services["gateway"].get("restart") == "unless-stopped",
                "production gateway restart policy changed",
            )

        if "gateway-preflight" in services:
            require(
                ports["gateway-preflight"]
                == [
                    {
                        "mode": "ingress",
                        "host_ip": "127.0.0.1",
                        "target": 8000,
                        "published": "8001",
                        "protocol": "tcp",
                    }
                ],
                "preflight gateway must publish exactly 127.0.0.1:8001",
            )
            require(
                services["gateway-preflight"].get("restart") == "no",
                "preflight gateway must not restart automatically",
            )
            database_url = (
                services["gateway-preflight"].get("environment", {}).get("DATABASE_URL", "")
            )
            require(
                database_url.endswith("/webaccess_preflight"),
                "preflight gateway must use the dedicated preflight database",
            )

        if "gateway" in services:
            database_url = services["gateway"].get("environment", {}).get("DATABASE_URL", "")
            require(
                "@postgres:5432/" in database_url,
                "production gateway must reach the compose PostgreSQL service",
            )
            require(
                not database_url.endswith("/webaccess_preflight"),
                "production gateway must not use the preflight database",
            )

        crawl4ai = services["crawl4ai"]
        require(
            int(crawl4ai.get("shm_size", 0)) == 1024**3,
            f"{case}: crawl4ai shm_size changed",
        )

        network = config.get("networks", {}).get("default", {})
        require(
            network.get("name") == "webaccess-ai-hermes",
            f"{case}: compose network is not isolated",
        )
        require(
            network.get("ipam", {}).get("config", [{}])[0].get("subnet") == "10.77.0.0/24",
            f"{case}: compose network subnet changed",
        )
        require(
            config.get("volumes", {}).get("pgdata", {}).get("name") == "webaccess-ai-hermes-pgdata",
            f"{case}: pgdata volume is not isolated",
        )

    print("compose: OK (hermes, production, preflight)")


def check_snippet_shape(path, *, proxy: bool, maintenance: bool) -> None:
    require(path.is_file(), f"missing {path}")
    text = path.read_text(encoding="utf-8")
    require(text.count("{") == text.count("}"), f"{path.name} has unbalanced braces")
    require(
        "search-ai-1859.duckdns.org" in text,
        f"{path.name} does not target the production domain",
    )
    require(
        text.count("# >>> webaccess-ai managed site >>>") == 1
        and text.count("# <<< webaccess-ai managed site <<<") == 1,
        f"{path.name} must carry exactly one managed-block marker pair",
    )
    if proxy:
        require(
            "127.0.0.1:8000" in text,
            f"{path.name} does not proxy to the loopback gateway",
        )
    if maintenance:
        require(
            'respond "maintenance" 503' in text,
            f"{path.name} does not return a controlled 503",
        )
    directives = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    require(
        not any(directive.startswith(("handle", "route", "import")) for directive in directives),
        f"{path.name} must not carry unrelated routing directives",
    )
    require(
        not INLINE_SECRET_RE.search(text),
        f"{path.name} contains an inline secret; use systemd credentials/environment",
    )


def check_caddy() -> bool:
    check_snippet_shape(CADDY_SNIPPET, proxy=True, maintenance=False)
    check_snippet_shape(MAINTENANCE_SNIPPET, proxy=False, maintenance=True)

    if shutil.which("caddy"):
        for snippet in (CADDY_SNIPPET, MAINTENANCE_SNIPPET):
            result = subprocess.run(
                [
                    "caddy",
                    "validate",
                    "--config",
                    str(snippet),
                    "--adapter",
                    "caddyfile",
                ],
                text=True,
                capture_output=True,
            )
            if result.returncode != 0:
                raise CheckError(
                    f"caddy validate failed for {snippet.name}: {result.stderr.strip()}"
                )
        print("caddy: OK (local binary)")
        return True

    print(
        "caddy: SKIP (no local caddy binary). Validate the snippet explicitly on the "
        "target; no Docker fallback is used because DOCKER_HOST/context may be remote:\n"
        "  ssh hermes-orenda 'caddy validate --config - --adapter caddyfile' "
        "< deploy/hermes/Caddyfile.webaccess"
    )
    return False


def main() -> int:
    try:
        check_compose()
        caddy_checked = check_caddy()
    except CheckError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    if not caddy_checked and os.environ.get("HERMES_CONFIG_REQUIRE_CADDY") == "1":
        print("FAIL: Caddy validation was required but no validator is available", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
