# SPDX-License-Identifier: GPL-2.0-or-later
"""Each tool on the large fixture (about 111k entries): time and result size.

Runs only when BEAN_MCP_LARGE_LEDGER names the large fixture:

    uv run python tests/fixtures/build.py --size large
    BEAN_MCP_LARGE_LEDGER=$PWD/tests/fixtures/out/large/main.beancount \\
        uv run pytest -s tests/test_large.py
"""

import json
import os
import shutil
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from harness import call, serve, text_of
from mcp import Client

LEDGER = os.environ.get("BEAN_MCP_LARGE_LEDGER")
pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not LEDGER, reason="BEAN_MCP_LARGE_LEDGER is not set"),
]

# Far below claude.ai's 240 s per call and the 30 s query worker limit.
MAX_SECONDS = 10.0
# A preview and an add each load the whole ledger once. Some MCP clients stop a
# call after 60 s by default.
MAX_WRITE_SECONDS = 60.0
# Both halves of one result together.
MAX_RESULT_CHARS = 40_000

CALLS: list[tuple[str, dict[str, Any]]] = [
    ("beancount_describe_ledger", {"include_bql": True}),
    ("beancount_list_accounts", {"limit": 500}),
    ("beancount_check_ledger", {"limit": 500}),
    ("beancount_query", {"bql": "SELECT date, narration, position", "limit": 500}),
    ("beancount_search_transactions", {"narration": "e", "limit": 500}),
    ("beancount_search_transactions", {"payee": "no such payee"}),
    (
        "beancount_get_balances",
        {"account": "Assets", "valuation": "market", "convert_to": "USD"},
    ),
    (
        "beancount_report_period",
        {
            "report": "income_statement",
            "start_date": "1970-01-01",
            "interval": "year",
            "depth": 1,
        },
    ),
    (
        "beancount_report_period",
        {
            "report": "balance_sheet",
            "start_date": "1970-01-01",
            "interval": "year",
            "depth": 2,
            "convert_to": "USD",
        },
    ),
    ("beancount_get_prices", {"commodity": "VEA", "limit": 500}),
    ("beancount_find_unmatched_transfers", {"account": "Assets:Transfers:Clearing"}),
]


@pytest.fixture(scope="module")
async def large(anyio_backend: str) -> AsyncIterator[Client]:
    async with serve({"BEANCOUNT_FILE": str(LEDGER)}) as client:
        await call(client, "beancount_describe_ledger")  # waits for the first load
        yield client


@pytest.mark.parametrize(("tool", "arguments"), CALLS, ids=[c[0] for c in CALLS])
async def test_tool_answers_in_time_and_size(
    large: Client, tool: str, arguments: dict[str, Any]
) -> None:
    await measure(large, tool, arguments)


async def test_get_entry_on_the_last_transaction(large: Client) -> None:
    last = await call(large, "beancount_search_transactions", start_date="2024-12-01")
    while last["next_cursor"]:
        last = await call(
            large,
            "beancount_search_transactions",
            start_date="2024-12-01",
            cursor=last["next_cursor"],
        )
    entry_id = last["transactions"][-1]["entry_id"]
    await measure(large, "beancount_get_entry", {"entry_id": entry_id})


async def test_a_write_answers_before_a_client_gives_up(tmp_path: Path) -> None:
    folder = shutil.copytree(Path(str(LEDGER)).parent, tmp_path / "ledger")
    env = {"BEANCOUNT_FILE": str(folder / Path(str(LEDGER)).name)}
    note = {
        "type": "note",
        "date": "2024-12-31",
        "account": "Assets:EU:Fictbank:Checking",
        "comment": "An invented note",
    }
    args = ["--write", "--write-file", "invented.beancount"]
    async with serve(env, args) as client:
        await call(client, "beancount_describe_ledger")
        started = time.monotonic()
        preview = await call(client, "beancount_preview_entries", entries=[note])
        previewed = time.monotonic()
        await call(
            client,
            "beancount_add_entries",
            text=preview["text"],
            digest=preview["digest"],
        )
        added = time.monotonic()
    print(f"\npreview: {previewed - started:.2f} s, add: {added - previewed:.2f} s")
    assert max(previewed - started, added - previewed) < MAX_WRITE_SECONDS


async def measure(large: Client, tool: str, arguments: dict[str, Any]) -> None:
    started = time.monotonic()
    result = await large.call_tool(tool, arguments)
    seconds = time.monotonic() - started
    size = len(text_of(result)) + len(json.dumps(result.structured_content))
    print(f"\n{tool}: {seconds:.2f} s, {size} characters")
    assert not result.is_error, text_of(result)
    assert seconds < MAX_SECONDS
    assert size < MAX_RESULT_CHARS
