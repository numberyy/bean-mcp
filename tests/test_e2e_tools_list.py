# SPDX-License-Identifier: GPL-2.0-or-later
"""tools/list is public API: a change to it must show as a reviewed diff.

After a reviewed change, write the new snapshot and the README's tool table
with
    UPDATE_SNAPSHOT=1 uv run pytest tests/test_e2e_tools_list.py
"""

import json
import os
import re
from pathlib import Path

import pytest
from mcp import Client

pytestmark = pytest.mark.anyio

SNAPSHOT = Path(__file__).parent / "snapshots" / "tools_list.json"
README = Path(__file__).parent.parent / "README.md"
TABLE = re.compile(r"(<!-- tools:start -->\n)(.*?)(<!-- tools:end -->)", re.DOTALL)
# The size on the wire (compact JSON), about 35,000 with ten tools. Clients
# without tool search load it all in each conversation.
MAX_TOOLS_LIST_CHARS = 40_000


async def test_tools_list_matches_the_snapshot(client: Client) -> None:
    tools = [
        t.model_dump(mode="json", by_alias=True, exclude_none=True)
        for t in (await client.list_tools()).tools
    ]
    current = json.dumps(tools, indent=2, sort_keys=True, ensure_ascii=False)
    if os.environ.get("UPDATE_SNAPSHOT"):
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(current + "\n")
    assert current + "\n" == SNAPSHOT.read_text(), (
        "tools/list changed; see the docstring"
    )
    assert len(json.dumps(tools, ensure_ascii=False)) < MAX_TOOLS_LIST_CHARS


async def test_readme_tool_table_matches_the_tools(client: Client) -> None:
    rows = [
        f"| `{t.name}` | {(t.description or '').replace('|', '/')} |"
        for t in (await client.list_tools()).tools
    ]
    table = "\n".join(["| Tool | What it does |", "|---|---|", *rows]) + "\n"
    readme = README.read_text()
    if os.environ.get("UPDATE_SNAPSHOT"):
        readme = TABLE.sub(lambda m: m[1] + table + m[3], readme)
        README.write_text(readme)
    match = TABLE.search(readme)
    assert match is not None, "README.md lost its tools:start and tools:end markers"
    assert match[2] == table, "The README tool table is stale; see the docstring"


async def test_every_tool_is_read_only_with_an_output_schema(client: Client) -> None:
    for tool in (await client.list_tools()).tools:
        assert tool.name.startswith("beancount_")
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is False
        assert tool.output_schema is not None
