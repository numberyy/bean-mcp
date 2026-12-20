# SPDX-License-Identifier: GPL-2.0-or-later
"""The money tools, end to end over stdio: balances, reports, prices, transfers.

Expected values come from tests/fixtures/invented.beancount.
"""

from pathlib import Path

import pytest
from harness import call, call_error, call_text, serve
from mcp import Client

pytestmark = pytest.mark.anyio

BROKER = "Assets:EU:Fictbroker"


def eur(number: str) -> dict[str, str]:
    return {"number": number, "currency": "EUR"}


async def balances(client: Client, **arguments: object) -> dict:
    return await call(client, "beancount_get_balances", **arguments)


def amounts(result: dict) -> dict[str, list]:
    return {a["account"]: a["amounts"] for a in result["accounts"]}


async def test_balances_in_units_with_a_total(client: Client) -> None:
    r = await balances(client, account=BROKER, as_of="2024-12-31")
    assert amounts(r) == {
        f"{BROKER}:Cash": [eur("1040.90")],
        f"{BROKER}:NORDX": [{"number": "25", "currency": "NORDX"}],
    }
    assert r["total"] == [eur("1040.90"), {"number": "25", "currency": "NORDX"}]
    assert r["as_of"] == "2024-12-31" and r["basis"] == "units"
    text = await call_text(client, "beancount_get_balances", account=BROKER)
    assert "| Total | 1040.90 EUR, 25 NORDX |" in text


async def test_as_of_includes_its_own_day(client: Client) -> None:
    nordx = f"{BROKER}:NORDX"
    before = await balances(client, account=nordx, as_of="2024-10-01")
    on_the_day = await balances(client, account=nordx, as_of="2024-10-02")
    assert before["total"][0]["number"] == "40"
    assert on_the_day["total"][0]["number"] == "25"


async def test_cost_and_market_value(client: Client) -> None:
    nordx = f"{BROKER}:NORDX"
    cost = await balances(client, account=nordx, as_of="2024-12-31", valuation="cost")
    assert cost["total"] == [eur("1030.00")] and cost["basis"] == "cost (book value)"
    market = await balances(
        client, account=nordx, as_of="2024-12-31", valuation="market"
    )
    assert market["total"] == [eur("1127.50")]  # 25 at 45.10 from 2024-10-01
    assert "on or before 2024-12-31" in market["basis"]
    usd = await balances(
        client, account=BROKER, as_of="2024-12-31", valuation="market", convert_to="USD"
    )
    assert usd["total"] == [{"number": "2413.43", "currency": "USD"}]
    assert usd["missing_prices"] == []


async def test_a_missing_price_keeps_the_units_and_says_so(client: Client) -> None:
    r = await balances(
        client, account="Assets:UK", as_of="2024-06-01", convert_to="EUR"
    )
    assert r["total"] == [{"number": "754.80", "currency": "GBP"}]
    assert r["missing_prices"] == ["GBP"]
    text = await call_text(
        client,
        "beancount_get_balances",
        account="Assets:UK",
        as_of="2024-06-01",
        convert_to="EUR",
    )
    assert "No price for: GBP" in text


async def test_balances_refuse_an_unknown_account(client: Client) -> None:
    error = await call_error(client, "beancount_get_balances", account="Assets:EU:Bank")
    assert 'account "Assets:EU:Bank" matches no account' in error


async def report(client: Client, **arguments: object) -> dict:
    return await call(client, "beancount_report_period", limit=500, **arguments)


def rows(result: dict) -> dict[str, list]:
    return {r["account"]: r["amounts"] for r in result["rows"]}


async def test_income_statement_by_quarter(client: Client) -> None:
    r = await report(
        client,
        report="income_statement",
        start_date="2024-01-01",
        end_date="2024-12-31",
        interval="quarter",
        depth=3,
    )
    assert [(p["start_date"], p["end_date"]) for p in r["periods"]] == [
        ("2024-01-01", "2024-03-31"),
        ("2024-04-01", "2024-06-30"),
        ("2024-07-01", "2024-09-30"),
        ("2024-10-01", "2024-12-31"),
    ]
    groceries = rows(r)["Expenses:EU:Groceries"]
    assert groceries[0] == [eur("63.20")] and groceries[2] == [eur("253.40")]
    assert rows(r)["Expenses:EU"][2] == [eur("255.90")]  # with the 2.50 fee
    assert rows(r)["Income:EU:Fictbroker"][3] == [eur("-70.90")]  # gain + dividend


async def test_report_dates_are_inclusive(client: Client) -> None:
    r = await report(
        client,
        report="income_statement",
        start_date="2024-09-14",
        end_date="2024-09-14",
        depth=3,
    )
    assert rows(r)["Expenses:EU:Groceries"] == [[eur("77.95")]]


async def test_balance_sheet_carries_balances_and_earnings(client: Client) -> None:
    r = await report(
        client,
        report="balance_sheet",
        start_date="2024-01-01",
        end_date="2024-12-31",
        interval="year",
    )
    assert rows(r)[f"{BROKER}:NORDX"] == [[{"number": "25", "currency": "NORDX"}]]
    assert rows(r)["Assets:Transfers:Clearing"] == [[eur("250.00")]]
    assert "Equity:Earnings:Current" in rows(r)
    assert "Income" not in rows(r) and "Assets:UK" not in rows(r)  # zero rows go


async def test_report_refuses_too_many_periods(client: Client) -> None:
    error = await call_error(
        client,
        "beancount_report_period",
        report="income_statement",
        start_date="2015-01-01",
        end_date="2024-12-31",
        interval="month",
    )
    assert "more than 60 periods" in error


async def test_prices_keep_explicit_apart_from_implied(client: Client) -> None:
    r = await call(client, "beancount_get_prices", commodity="NORDX")
    assert [(p["date"], p["price"]["number"], p["source"]) for p in r["prices"]] == [
        ("2024-04-01", "41.20", "explicit"),
        ("2024-04-03", "41.20", "implied"),
        ("2024-07-01", "43.75", "explicit"),
        ("2024-10-01", "45.10", "explicit"),
        ("2024-10-02", "45.10", "implied"),
    ]
    explicit = await call(
        client, "beancount_get_prices", commodity="NORDX", source="explicit"
    )
    assert len(explicit["prices"]) == 3
    error = await call_error(client, "beancount_get_prices", commodity="NORD")
    assert 'commodity "NORD" has no prices' in error and "NORDX" in error


async def test_prices_in_one_currency(tmp_path: Path) -> None:
    ledger = tmp_path / "main.beancount"
    ledger.write_text(
        "2024-01-02 price FUND 5.00 EUR\n2024-01-02 price FUND 5.40 USD\n"
    )
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        r = await call(
            client, "beancount_get_prices", commodity="FUND", quote_currency="USD"
        )
        assert [p["price"] for p in r["prices"]] == [
            {"number": "5.40", "currency": "USD"}
        ]


async def test_implied_prices_from_the_plugin_count_once(tmp_path: Path) -> None:
    ledger = tmp_path / "main.beancount"
    ledger.write_text(
        'plugin "beancount.plugins.implicit_prices"\n'
        "2024-01-01 open Assets:Cash EUR\n2024-01-01 open Assets:Fund FUND\n"
        '2024-01-02 * "Buy"\n  Assets:Fund  10 FUND {5.00 EUR}\n  Assets:Cash\n'
    )
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        r = await call(client, "beancount_get_prices", commodity="FUND")
        assert [(p["source"], p["price"]["number"]) for p in r["prices"]] == [
            ("implied", "5.00")
        ]


async def test_unmatched_transfers_within_a_window(client: Client) -> None:
    clearing = "Assets:Transfers:Clearing"
    week = await call(client, "beancount_find_unmatched_transfers", account=clearing)
    assert [(g["date"], g["amount"]) for g in week["legs"]] == [
        ("2024-09-10", eur("250.00"))
    ]
    assert week["legs"][0]["line"] == 76
    two_days = await call(
        client, "beancount_find_unmatched_transfers", account=clearing, window_days=2
    )
    assert [g["date"] for g in two_days["legs"]] == [
        "2024-03-01",
        "2024-03-04",
        "2024-09-10",
    ]
    error = await call_error(
        client, "beancount_find_unmatched_transfers", account="Assets:Transfers"
    )
    assert "matches no account" in error and clearing in error
