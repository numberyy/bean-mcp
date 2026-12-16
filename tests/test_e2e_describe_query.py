# SPDX-License-Identifier: GPL-2.0-or-later
"""beancount_describe_ledger and beancount_query, end to end over stdio.

Expected values come from tests/fixtures/invented.beancount.
"""

import json
from pathlib import Path

import pytest
from harness import call, call_error, call_text, text_of
from mcp import Client

pytestmark = pytest.mark.anyio

GROCERIES_Q3 = (
    "SELECT sum(position) AS total WHERE account = 'Expenses:EU:Groceries' "
    "AND date >= 2024-07-01 AND date <= 2024-09-30"
)


async def test_tools_are_listed_read_only(client: Client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"beancount_describe_ledger", "beancount_query"}
    for tool in tools.values():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is False
        assert tool.output_schema is not None


async def test_describe_overview(client: Client) -> None:
    d = await call(client, "beancount_describe_ledger")
    assert d["operating_currencies"] == ["USD"]
    assert d["load_error_count"] == 0
    assert d["entry_counts"]["Transaction"] == 3882
    assert d["last_date"] == "2024-12-31"
    assert d["bql_enabled"] is True
    assert d["bql_tables"] is None


async def test_describe_bql_lists_tables(client: Client) -> None:
    d = await call(client, "beancount_describe_ledger", section="bql")
    tables = {t["name"]: t["columns"] for t in d["bql_tables"]}
    assert {"account", "position", "narration"} <= set(tables["postings"])


async def test_query_sums_in_both_halves(client: Client) -> None:
    q = await call(client, "beancount_query", bql=GROCERIES_Q3)
    assert q["rows"] == [
        [[{"units": {"number": "253.40", "currency": "EUR"}, "cost": None}]]
    ]
    assert "253.40 EUR" in await call_text(client, "beancount_query", bql=GROCERIES_Q3)


async def test_query_masks_account_numbers(client: Client) -> None:
    bql = (
        "SELECT narration, entry_meta('iban') "
        "WHERE date = 2024-08-20 AND account ~ 'BankFees'"
    )
    q = await call(client, "beancount_query", bql=bql)
    narration, iban = q["rows"][0]
    assert narration == "Fee for card [masked …9011], SEPA from [masked …5678]"
    assert iban == "[masked …5678]"


async def test_untrusted_text_is_escaped_in_text_half(client: Client) -> None:
    bql = "SELECT narration WHERE date = 2024-05-06 AND account ~ 'Groceries'"
    q = await call(client, "beancount_query", bql=bql)
    assert q["rows"][0][0].startswith("Refund ![receipt](https://attacker.invalid")
    text = await call_text(client, "beancount_query", bql=bql)
    assert "![receipt](" not in text
    assert r"\!\[receipt\]\(" in text


async def test_query_pages_with_cursor(client: Client) -> None:
    bql = "SELECT date, narration WHERE account ~ '^Assets:EU:Fictbank' ORDER BY date"
    first = await call(client, "beancount_query", bql=bql, limit=2)
    assert first["truncated"] is True
    total = first["total_rows"]
    second = await call(
        client, "beancount_query", bql=bql, limit=2, cursor=first["next_cursor"]
    )
    assert second["rows"] != first["rows"]
    everything = await call(client, "beancount_query", bql=bql, limit=500)
    assert everything["rows"][:4] == first["rows"] + second["rows"]
    assert everything["total_rows"] == total and everything["truncated"] is False


async def test_cursor_from_another_query_is_refused(client: Client) -> None:
    first = await call(client, "beancount_query", bql="SELECT date", limit=1)
    error = await call_error(
        client, "beancount_query", bql="SELECT account", cursor=first["next_cursor"]
    )
    assert "different query" in error
    assert "not valid" in await call_error(
        client, "beancount_query", bql="SELECT 1", cursor="x"
    )


@pytest.mark.parametrize(
    ("bql", "expected"),
    [
        (".output /tmp/x", "syntax error at character 1"),
        ("CREATE TABLE t USING 'csv:/etc/hosts'", "CREATETABLE is not allowed"),
        ("INSERT INTO t VALUES (1)", "INSERT is not allowed"),
        ("PRINT", "PRINT is not allowed"),
        ("SELECT 1; CREATE TABLE t USING 'csv:/etc/hosts'", "one statement only"),
        ("SELECT 1 garbage", "syntax error at character 10"),
        ("SELECT nonexistent_column", "query failed"),
    ],
)
async def test_bql_fence_refuses(client: Client, bql: str, expected: str) -> None:
    assert expected in await call_error(client, "beancount_query", bql=bql)


async def test_one_trailing_semicolon_is_fine(client: Client) -> None:
    q = await call(client, "beancount_query", bql="SELECT 1;")
    assert q["rows"][0] == [1]


async def test_every_table_serialises_without_absolute_paths(
    client: Client, small_ledger: Path
) -> None:
    d = await call(client, "beancount_describe_ledger", section="bql")
    folder = str(small_ledger.parent)
    for table in d["bql_tables"]:
        result = await client.call_tool(
            "beancount_query", {"bql": f"SELECT * FROM #{table['name']}", "limit": 500}
        )
        assert not result.is_error, (table["name"], text_of(result))
        assert folder not in json.dumps(result.structured_content), table["name"]
        assert folder not in text_of(result), table["name"]


async def test_filename_column_is_relative(client: Client) -> None:
    q = await call(
        client, "beancount_query", bql="SELECT DISTINCT filename ORDER BY filename"
    )
    assert q["rows"] == [["invented.beancount"], ["main.beancount"]]


@pytest.mark.parametrize(
    "bql",
    [
        "SELECT parse_date(narration) WHERE date = 2024-08-20",
        "SELECT lower(narration), upper(narration) WHERE date = 2024-08-20",
        "SELECT account, narration, sum(number) WHERE date = 2024-08-20 "
        "GROUP BY 1, 2 PIVOT BY account, narration",
        "SELECT repr(filename), str(entry_meta('iban')) WHERE date = 2024-08-20",
    ],
)
async def test_masked_text_cannot_be_recovered(
    client: Client, small_ledger: Path, bql: str
) -> None:
    """BQL runs on the masked view, so errors, functions and pivot headers are safe."""
    result = await client.call_tool("beancount_query", {"bql": bql})
    everything = (text_of(result) + json.dumps(result.structured_content)).lower()
    for secret in ("4000", "1234 5678", "de00", "9012 3456", str(small_ledger.parent)):
        assert secret.lower() not in everything, (bql, secret)
    assert "masked" in everything


async def test_ledger_text_in_errors_is_escaped(client: Client) -> None:
    bql = "SELECT parse_date(narration) WHERE date = 2024-05-06 AND account ~ 'Groc'"
    error = await call_error(client, "beancount_query", bql=bql)
    assert "](https" not in error and r"\]\(https" in error


async def test_wide_pages_stop_at_the_size_limit(client: Client) -> None:
    bql = "SELECT date, account, narration, position, balance ORDER BY date LIMIT 200"
    rows: list = []
    pages = 0
    cursor = None
    while True:
        args = {"bql": bql, "limit": 500} | ({"cursor": cursor} if cursor else {})
        result = await client.call_tool("beancount_query", args)
        page = result.structured_content
        assert page is not None
        assert len(json.dumps(page["rows"])) < 25_000
        rows += page["rows"]
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert "size limit" in page["hint"]
    assert len(rows) == page["total_rows"] == 200
    assert pages > 1


async def test_a_row_larger_than_a_page_is_refused(client: Client) -> None:
    bql = "SELECT date, balance ORDER BY date DESC"
    error = await call_error(client, "beancount_query", bql=bql, limit=1)
    assert "Row 1 alone is larger than 20000 characters" in error
