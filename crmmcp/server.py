"""MCP server over the sample CRM, speaking stdio.

CRM_TOOLSET picks the tools: `designed` (default) or `naive` (generic CRUD).
CRM_DB is the SQLite file, CRM_USER the signed-in sales rep, CRM_TODAY the date.

Run:  python -m crmmcp.server
"""
from __future__ import annotations

import os

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer

from . import rules, store, tools_designed, tools_naive

load_dotenv()


def build(toolset: str | None = None) -> MCPServer:
    toolset = (toolset or os.getenv("CRM_TOOLSET", "designed")).strip()
    server = MCPServer(
        name="sample-crm",
        instructions=f"Sales CRM for {store.acting_user()}. Today is {store.today().isoformat()}.\n{rules.RULES_TEXT}",
    )
    {"designed": tools_designed, "naive": tools_naive}[toolset].register(server)
    return server


def main() -> None:
    db = os.getenv("CRM_DB") or str(store.ROOT / "crm.db")
    if not os.path.exists(db):
        store.create(store.Path(db))
    build().run("stdio")


if __name__ == "__main__":
    main()
