# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end helpers: tests talk MCP to a real bean-mcp process, over stdio or HTTP."""

import json
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.stdio import get_default_environment
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from bean_mcp.tokens import new_token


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


@dataclass
class HttpServer:
    url: str
    tokens: dict[str, str]
    process: subprocess.Popen[bytes]
    log_file: Path

    def log(self) -> str:
        return self.log_file.read_text()

    def headers(self, caller: str = "laptop") -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[caller]}"}

    @asynccontextmanager
    async def connect(
        self, caller: str = "laptop", mode: str = "auto"
    ) -> AsyncIterator[Client]:
        async with httpx2.AsyncClient(headers=self.headers(caller), timeout=60) as http:
            transport = streamable_http_client(f"{self.url}/mcp", http_client=http)
            async with Client(transport, mode=mode) as client:
                yield client


@contextmanager
def serve_http(
    ledger: Path, args: list[str] | None = None, callers: tuple[str, ...] = ("laptop",)
) -> Iterator[HttpServer]:
    """Start bean-mcp on a free loopback port, with a new token for each caller."""
    made = {name: new_token(name) for name in callers}
    with tempfile.TemporaryDirectory() as folder:
        token_file, log_file = Path(folder, "tokens"), Path(folder, "log")
        token_file.write_text("".join(f"{line}\n" for _, line in made.values()))
        with log_file.open("wb") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "bean_mcp", "--ledger", str(ledger)]
                + ["--http", "127.0.0.1:0", "--token-file", str(token_file)]
                + (args or []),
                env=get_default_environment(),
                stderr=log,
            )
        try:
            url = _wait_until_it_answers(process, log_file)
            tokens = {name: token for name, (token, _) in made.items()}
            yield HttpServer(url, tokens, process, log_file)
        finally:
            process.terminate()
            process.wait(60)


def _wait_until_it_answers(process: subprocess.Popen[bytes], log_file: Path) -> str:
    deadline = time.monotonic() + 30
    while process.poll() is None and time.monotonic() < deadline:
        if found := re.search(r"listens on (http://\S+)/mcp", log_file.read_text()):
            try:
                assert httpx2.get(f"{found[1]}/health").text == "ok"
                return found[1]
            except httpx2.ConnectError:
                pass
        time.sleep(0.02)
    raise AssertionError(f"the HTTP server did not start: {log_file.read_text()}")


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
