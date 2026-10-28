"""wai — command line client for the webaccess-ai search gateway.

Usage:
    export WAI_URL=https://search-ai-1859.duckdns.org
    export WAI_TOKEN=at_...

    wai search "python asyncio" --max-results 3
    wai search "openai" --category news --time-range day
    wai search "rust" --provider serper
    wai extract https://example.com https://python.org
    wai stats
    wai health
"""

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

DEFAULT_URL = "https://search-ai-1859.duckdns.org"


def _client(args: argparse.Namespace) -> httpx.Client:
    base_url = (args.url or os.environ.get("WAI_URL") or DEFAULT_URL).rstrip("/")
    token = args.token or os.environ.get("WAI_TOKEN") or ""
    if not token:
        raise SystemExit("WAI_TOKEN is not set (create an agent token in /admin/tokens)")
    return httpx.Client(
        base_url=base_url,
        headers={"X-Search-Token": token},
        timeout=httpx.Timeout(180.0, connect=10.0),
    )


def _fail(response: httpx.Response) -> int:
    print(f"HTTP {response.status_code}: {response.text[:500]}", file=sys.stderr)
    return 1


def cmd_search(args: argparse.Namespace) -> int:
    payload: dict[str, object] = {
        "query": args.query,
        "category": args.category,
        "max_results": args.max_results,
        "language": args.language,
    }
    if args.provider:
        providers = [p.strip() for p in args.provider.split(",") if p.strip()]
        payload["provider"] = providers[0] if len(providers) == 1 else providers
    if args.time_range:
        payload["time_range"] = args.time_range
    if args.no_fallback:
        payload["allow_fallback"] = False

    with _client(args) as client:
        response = client.post("/v1/search", json=payload)

    if response.status_code != 200:
        return _fail(response)
    data = response.json()

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    attempted = ", ".join(f"{a['provider']}:{a['status']}" for a in data["attempts"])
    print(f"provider: {data['provider_used']}  ({data['took_ms']} ms)  [{attempted}]")
    if not data["results"]:
        print("no results")
        return 0
    for number, item in enumerate(data["results"], 1):
        snippet = (item.get("snippet") or "").replace("\n", " ")[:200]
        print(f"\n{number}. {item['title']}")
        print(f"   {item['url']}")
        if snippet:
            print(f"   {snippet}")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    with _client(args) as client:
        response = client.post("/v1/extract", json={"urls": args.urls})

    if response.status_code != 200:
        return _fail(response)
    data = response.json()

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    print(f"provider: {data['provider_used']}  ({data['took_ms']} ms)")
    for page in data["pages"]:
        status = "ok" if page["success"] else f"fail: {page['error']}"
        print(f"\n== {page['url']} — {status}, {len(page['markdown'])} chars")
        if page["success"]:
            if args.save:
                directory = Path(args.save)
                directory.mkdir(parents=True, exist_ok=True)
                name = page["url"].split("//", 1)[-1].replace("/", "_")[:80] or "page"
                target = directory / f"{name}.md"
                target.write_text(page["markdown"], encoding="utf-8")
                print(f"   saved: {target}")
            if not args.save:
                print(page["markdown"][: args.preview])
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    with _client(args) as client:
        response = client.get("/v1/stats")
    if response.status_code != 200:
        return _fail(response)
    data = response.json()

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    print(f"{'provider':10} {'cap':8} {'enabled':8} {'used':>6} {'quota':>7} {'cooling'}")
    for provider in data["providers"]:
        quota = provider["quota"] if provider["quota"] is not None else "∞"
        print(
            f"{provider['type']:10} {provider['capability']:8} "
            f"{str(provider['enabled']):8} {provider['used']:>6} {str(quota):>7} "
            f"{provider['cooling']}"
        )
    print(
        f"\ntoday: {data['today_total']} attempts, "
        f"{data['today_ok']} ok, {data['today_errors']} errors"
    )
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    base_url = (args.url or os.environ.get("WAI_URL") or DEFAULT_URL).rstrip("/")
    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        health = client.get("/healthz")
        ready = client.get("/readyz")
    print(f"healthz: {health.status_code} {health.text[:200]}")
    print(f"readyz:  {ready.status_code} {ready.text[:200]}")
    return 0 if health.status_code == 200 and ready.status_code == 200 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wai", description="webaccess-ai search gateway CLI")
    parser.add_argument("--url", help="gateway base URL (env WAI_URL)")
    parser.add_argument("--token", help="agent token (env WAI_TOKEN)")

    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search", help="web search via the gateway")
    search.add_argument("query")
    search.add_argument(
        "--category",
        default="general",
        choices=["general", "news", "images", "videos", "science", "it"],
    )
    search.add_argument("--max-results", type=int, default=5)
    search.add_argument("--language", default="ru")
    search.add_argument("--time-range", choices=["day", "week", "month", "year"])
    search.add_argument("--provider", help="force provider or comma-separated chain")
    search.add_argument("--no-fallback", action="store_true")
    search.add_argument("--json", action="store_true", help="raw JSON output")
    search.set_defaults(func=cmd_search)

    extract = sub.add_parser("extract", help="fetch full pages as markdown (Crawl4AI)")
    extract.add_argument("urls", nargs="+")
    extract.add_argument("--save", metavar="DIR", help="write markdown files to DIR")
    extract.add_argument("--preview", type=int, default=400, help="chars to print")
    extract.add_argument("--json", action="store_true", help="raw JSON output")
    extract.set_defaults(func=cmd_extract)

    stats = sub.add_parser("stats", help="provider quotas and daily counters")
    stats.add_argument("--json", action="store_true", help="raw JSON output")
    stats.set_defaults(func=cmd_stats)

    health = sub.add_parser("health", help="liveness/readiness")
    health.set_defaults(func=cmd_health)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except httpx.ConnectError as exc:
        print(f"connection failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
