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
from typing import Any

import pytest
from harness import call, serve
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
        assert tool.input_schema["additionalProperties"] is False


# One successful end-to-end call for each tool, on the small fixture. A new
# tool fails the test below until it has an entry here.
CALLS: dict[str, dict[str, Any]] = {
    "beancount_describe_ledger": {"section": "bql"},
    "beancount_list_accounts": {"prefix": "Assets:US"},
    "beancount_search_transactions": {"payee": "Fictbroker", "narration": "Sell"},
    "beancount_get_entry": {},  # its entry_id comes from the search above
    "beancount_get_balances": {"account": "Assets:EU:Fictbank"},
    "beancount_report_period": {
        "report": "income_statement",
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
    },
    "beancount_get_prices": {"commodity": "NORDX"},
    "beancount_find_unmatched_transfers": {"account": "Assets:Transfers:Clearing"},
    "beancount_check_ledger": {},
    "beancount_query": {"bql": "SELECT date, narration LIMIT 1"},
}


@pytest.mark.parametrize("args", [[], ["--no-bql"]], ids=["default", "no-bql"])
async def test_every_listed_tool_has_an_end_to_end_call(
    small_ledger: Path, args: list[str]
) -> None:
    async with serve({"BEANCOUNT_FILE": str(small_ledger)}, args) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        assert not set(names) - set(CALLS), "add an end-to-end call to CALLS"
        assert ("beancount_query" in names) == (args == [])
        found = await call(
            client,
            "beancount_search_transactions",
            **CALLS["beancount_search_transactions"],
        )
        entry_id = found["transactions"][0]["entry_id"]
        for name in names:
            arguments = CALLS[name]
            if name == "beancount_get_entry":
                arguments = {"entry_id": entry_id}
            await call(client, name, **arguments)
