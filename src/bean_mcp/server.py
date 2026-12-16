# SPDX-License-Identifier: GPL-2.0-or-later
"""The MCP adapter. Phase 0: an empty server that starts with no settings."""

from importlib.metadata import version

from mcp.server import MCPServer


def build_server() -> MCPServer:
    return MCPServer(
        "bean-mcp",
        title="Beancount (local ledger)",
        description="Read-first access to a local Beancount ledger.",
        version=version("bean-mcp"),
    )


def main() -> None:
    build_server().run("stdio")
