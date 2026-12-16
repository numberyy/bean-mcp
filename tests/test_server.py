# SPDX-License-Identifier: GPL-2.0-or-later
import pytest
from mcp import Client

from bean_mcp.server import build_server


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_empty_server_lists_no_tools(mode: str) -> None:
    async with Client(build_server(), mode=mode) as client:
        assert (await client.list_tools()).tools == []
