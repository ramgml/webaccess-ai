"""Manual smoke test for the webaccess-ai MCP server (stdio transport).

Requires network access and an agent token:

    export WAI_URL=https://search-ai-1859.duckdns.org
    export WAI_TOKEN=at_...
    uv run python tools/mcp_smoke_test.py
"""

import asyncio
import os
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = str(Path(__file__).with_name("webaccess_mcp.py"))


def _first_text(result: object) -> str:
    """MCP results may carry text, images or resources; take the first text block."""
    content = getattr(result, "content", [])
    for item in content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            return text
    return ""


async def main() -> None:
    params = StdioServerParameters(
        command="uv",
        args=["run", "--with", "mcp", "--with", "httpx", "python", SERVER],
        env=dict(os.environ),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            print("tools:", sorted(t.name for t in tools.tools))

            stats = await session.call_tool("web_stats", {})
            print("stats:", _first_text(stats)[:160].replace("\n", " "))

            search = await session.call_tool(
                "web_search", {"query": "model context protocol", "max_results": 1}
            )
            print("search:", _first_text(search)[:200].replace("\n", " | "))


if __name__ == "__main__":
    asyncio.run(main())
