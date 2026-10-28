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


class GatewayError(RuntimeError):
    """A failed gateway call, formatted so the agent sees *why* it failed."""

    def __init__(self, status_code: int | None, body: str) -> None:
        super().__init__(f"HTTP {status_code}: {body}")
        self.status_code = status_code
        self.body = body

    def describe(self) -> str:
        if self.status_code is None:
            return f"gateway unreachable: {self.body[:500]}"
        prefix = f"HTTP {self.status_code}"
        try:
            payload = json.loads(self.body)
        except ValueError:
            return f"{prefix}: {self.body[:500]}"
        detail = payload.get("detail", payload) if isinstance(payload, dict) else payload
        if not isinstance(detail, dict):
            return f"{prefix}: {detail}"
        lines = [f"{prefix}: {detail.get('message', 'request failed')}"]
        if detail.get("retry_after_s") is not None:
            lines.append(f"retry after {detail['retry_after_s']}s")
        for attempt in detail.get("attempts") or []:
            line = f"  - {attempt.get('provider')}: {attempt.get('status')}"
            if attempt.get("detail"):
                line += f" ({attempt['detail']})"
            lines.append(line)
        return "\n".join(lines)


def _request(method: str, path: str, payload: dict[str, object] | None = None) -> dict:
    if not TOKEN:
        raise GatewayError(None, "WAI_TOKEN is not set (create an agent token in /admin/tokens)")
    try:
        with httpx.Client(
            base_url=BASE_URL,
            headers={"X-Search-Token": TOKEN},
            # server-side budgets top out at 120s; leave room for transport overhead
            timeout=httpx.Timeout(180.0, connect=10.0),
        ) as client:
            response = client.request(method, path, json=payload)
    except httpx.HTTPError as exc:
        raise GatewayError(None, f"{type(exc).__name__}: {exc}") from exc
    if response.is_error:
        raise GatewayError(response.status_code, response.text)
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

    try:
        data = _request("POST", "/v1/search", payload)
    except GatewayError as exc:
        return exc.describe()
    attempts = ", ".join(f"{a['provider']}:{a['status']}" for a in data["attempts"])
    lines = [f"provider: {data['provider_used']} ({data['took_ms']} ms) [{attempts}]"]
    for number, item in enumerate(data["results"], 1):
        snippet = (item.get("snippet") or "").replace("\n", " ")[:300]
        lines.append(f"{number}. {item['title']}\n   {item['url']}\n   {snippet}")
    return "\n".join(lines) if data["results"] else f"no results ({attempts})"


@server.tool()
def web_extract(urls: list[str], max_chars: int = 20000) -> str:
    """Fetch full page content as clean markdown (Crawl4AI); up to 10 URLs per call.

    Large batches get a proportionally larger timeout; on failure the gateway
    reports which provider failed and why (including retry hints).
    """
    try:
        data = _request("POST", "/v1/extract", {"urls": urls})
    except GatewayError as exc:
        return exc.describe()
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
    try:
        data = _request("GET", "/v1/stats")
    except GatewayError as exc:
        return exc.describe()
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
