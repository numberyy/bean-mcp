# SPDX-License-Identifier: GPL-2.0-or-later
"""The task tools, end to end over stdio.

Expected values come from tests/fixtures/invented.beancount.
"""

from pathlib import Path

import pytest
from harness import call, call_error, call_text, serve
from mcp import Client

pytestmark = pytest.mark.anyio


async def test_list_accounts_in_a_subtree(client: Client) -> None:
    r = await call(client, "beancount_list_accounts", prefix="Assets:EU:Fictbank")
    assert r["accounts"] == [
        {
            "account": f"Assets:EU:Fictbank:{name}",
            "open_date": "2024-01-01",
            "close_date": None,
            "currencies": ["EUR"],
        }
        for name in ("Checking", "Savings")
    ]
    text = await call_text(client, "beancount_list_accounts", prefix="Assets:EU")
    assert "| Assets:EU:Fictbroker:NORDX | 2024-01-01 |  | NORDX |" in text


async def test_closed_accounts_and_inclusive_dates(client: Client) -> None:
    async def names(**arguments: object) -> list[str]:
        r = await call(
            client, "beancount_list_accounts", prefix="Assets:UK", **arguments
        )
        return [a["account"] for a in r["accounts"]]

    current = "Assets:UK:Testbank:Current"
    assert await names() == []
    assert await names(include_closed=True) == [current]
    assert await names(as_of="2024-07-01") == [current]  # open on its close date
    assert await names(as_of="2024-07-02") == []
    assert await names(as_of="2023-12-31", include_closed=True) == []


async def test_unknown_prefix_names_the_closest_accounts(client: Client) -> None:
    error = await call_error(
        client, "beancount_list_accounts", prefix="Assets:EU:Fictbnk:Checking"
    )
    assert 'prefix "Assets:EU:Fictbnk:Checking" matches no account' in error
    assert '"Assets:EU:Fictbank:Checking"' in error
    assert 'beancount_list_accounts(prefix="Assets")' in error


async def test_list_accounts_pages_with_cursor(client: Client) -> None:
    everything = await call(client, "beancount_list_accounts", prefix="Assets")
    first = await call(client, "beancount_list_accounts", prefix="Assets", limit=3)
    assert first["truncated"] is True and len(first["accounts"]) == 3
    rest = await call(
        client,
        "beancount_list_accounts",
        prefix="Assets",
        cursor=first["next_cursor"],
    )
    assert first["accounts"] + rest["accounts"] == everything["accounts"]
    error = await call_error(
        client, "beancount_list_accounts", prefix="Income", cursor=first["next_cursor"]
    )
    assert "other arguments" in error


async def test_an_input_over_its_limit_names_the_parameter(client: Client) -> None:
    error = await call_error(client, "beancount_list_accounts", prefix="A" * 201)
    assert "prefix" in error and "200" in error


async def test_check_ledger_without_errors(client: Client) -> None:
    r = await call(client, "beancount_check_ledger")
    assert r["errors"] == [] and r["total_rows"] == 0 and r["load_error_count"] == 0
    assert "no errors" in await call_text(client, "beancount_check_ledger")


async def test_check_ledger_lists_errors_with_relative_files(tmp_path: Path) -> None:
    ledger = tmp_path / "books" / "main.beancount"
    ledger.parent.mkdir()
    ledger.write_text(
        "2024-01-01 open Assets:Cash EUR\n"
        + "".join(f"2024-01-{day:02d} balance Assets:Cash 1 EUR\n" for day in (2, 3, 4))
    )
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        r = await call(client, "beancount_check_ledger", limit=2)
        assert r["load_error_count"] == 3 and r["total_rows"] == 3
        assert [(e["file"], e["line"]) for e in r["errors"]] == [
            ("main.beancount", 2),
            ("main.beancount", 3),
        ]
        assert "Balance failed" in r["errors"][0]["message"]
        assert r["truncated"] is True
        text = await call_text(client, "beancount_check_ledger")
        assert str(tmp_path) not in text and "| main.beancount | 4 |" in text
