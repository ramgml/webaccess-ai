"""webaccess-ai MCP server: web_search / web_extract / web_stats tools.

Run:
    WAI_URL=https://search-ai-1859.duckdns.org WAI_TOKEN=at_... \
        uv run --with mcp --with httpx python tools/webaccess_mcp.py

MCP client config (stdio):
    command: uv
    args: ["run", "--with", "mcp", "--with", "httpx", "python", "<repo>/tools/webaccess_mcp.py"]
    env:  WAI_URL, WAI_TOKEN
"""

import json
import logging
import os

import httpx
from mcp.server.mcpserver import MCPServer

# keep stderr clean for MCP stdio clients
logging.getLogger("httpx").setLevel(logging.WARNING)

DEFAULT_URL = "https://search-ai-1859.duckdns.org"
BASE_URL = os.environ.get("WAI_URL", DEFAULT_URL).rstrip("/")
TOKEN = os.environ.get("WAI_TOKEN", "")

server = MCPServer("webaccess-ai")


def _request(method: str, path: str, payload: dict[str, object] | None = None) -> dict:
    if not TOKEN:
        raise RuntimeError("WAI_TOKEN is not set (create an agent token in /admin/tokens)")
    with httpx.Client(
        base_url=BASE_URL,
        headers={"X-Search-Token": TOKEN},
        timeout=httpx.Timeout(120.0, connect=10.0),
    ) as client:
        response = client.request(method, path, json=payload)
        response.raise_for_status()
        return response.json()


@server.tool()
def web_search(
    query: str,
    category: str = "general",
    max_results: int = 5,
    language: str = "ru",
    provider: str | None = None,
    time_range: str | None = None,
) -> str:
    """Search the web through the gateway (round-robin Tavily/Serper/Exa, SearXNG fallback).

    category: general | news | images | videos | science | it
    provider: optional override, e.g. "serper" or "tavily,serper"
    time_range: optional day | week | month | year
    """
    payload: dict[str, object] = {
        "query": query,
        "category": category,
        "max_results": max_results,
        "language": language,
    }
    if provider:
        parts = [p.strip() for p in provider.split(",") if p.strip()]
        payload["provider"] = parts[0] if len(parts) == 1 else parts
    if time_range:
        payload["time_range"] = time_range

    data = _request("POST", "/v1/search", payload)
    attempts = ", ".join(f"{a['provider']}:{a['status']}" for a in data["attempts"])
    lines = [f"provider: {data['provider_used']} ({data['took_ms']} ms) [{attempts}]"]
    for number, item in enumerate(data["results"], 1):
        snippet = (item.get("snippet") or "").replace("\n", " ")[:300]
        lines.append(f"{number}. {item['title']}\n   {item['url']}\n   {snippet}")
    return "\n".join(lines) if data["results"] else f"no results ({attempts})"


@server.tool()
def web_extract(urls: list[str], max_chars: int = 20000) -> str:
    """Fetch full page content as clean markdown (Crawl4AI); up to 10 URLs per call."""
    data = _request("POST", "/v1/extract", {"urls": urls})
    sections: list[str] = [f"provider: {data['provider_used']} ({data['took_ms']} ms)"]
    for page in data["pages"]:
        if page["success"]:
            markdown = page["markdown"][:max_chars]
            sections.append(f"# {page['url']} ({len(page['markdown'])} chars)\n{markdown}")
        else:
            sections.append(f"# {page['url']} — FAILED: {page['error']}")
    return "\n\n".join(sections)


@server.tool()
def web_stats() -> str:
    """Provider quotas, cooldowns and today's attempt counters."""
    data = _request("GET", "/v1/stats")
    providers = [
        {
            "type": p["type"],
            "capability": p["capability"],
            "enabled": p["enabled"],
            "used": p["used"],
            "quota": p["quota"],
            "remaining": p["remaining"],
            "cooling": p["cooling"],
        }
        for p in data["providers"]
    ]
    return json.dumps(
        {
            "providers": providers,
            "today_total": data["today_total"],
            "today_ok": data["today_ok"],
            "today_errors": data["today_errors"],
        },
        ensure_ascii=False,
        indent=2,
    )


if __name__ == "__main__":
    server.run()
