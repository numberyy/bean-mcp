# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end helpers: tests talk MCP over stdio to a real bean-mcp process."""

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.client.stdio import get_default_environment
from mcp.types import CallToolResult


@asynccontextmanager
async def serve(
    env: dict[str, str] | None = None, args: list[str] | None = None
) -> AsyncIterator[Client]:
    """Start bean-mcp with only these settings and connect a client to it."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bean_mcp", *(args or [])],
        env={**get_default_environment(), **(env or {})},
        cwd="/",  # some clients start servers in /; relative paths must not work
    )
    async with Client(params) as client:
        yield client


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def call(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    """Call a tool that must succeed; return its structured half."""
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, text_of(result)
    assert result.structured_content is not None
    return result.structured_content


async def call_text(client: Client, tool: str, **arguments: Any) -> str:
    """Call a tool that must succeed; return its text half."""
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, text_of(result)
    return text_of(result)


async def call_error(client: Client, tool: str, **arguments: Any) -> str:
    """Call a tool that must fail with a tool error; return the error text."""
    result = await client.call_tool(tool, arguments)
    assert result.is_error, json.dumps(result.structured_content)
    return text_of(result)
