# SPDX-License-Identifier: GPL-2.0-or-later
"""Server start, settings, refusals and reloads, end to end over stdio."""

import json
import shutil
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

import anyio
import pytest
from harness import call, call_error, serve, text_of
from mcp import Client

from bean_mcp.settings import parse_args

pytestmark = pytest.mark.anyio

CHECKING = "SELECT sum(position) WHERE account = 'Assets:EU:Fictbank:Checking'"


def copy_ledger(small_ledger: Path, tmp_path: Path) -> Path:
    folder = tmp_path / "ledger"
    shutil.copytree(small_ledger.parent, folder)
    return folder / "main.beancount"


def units(query: dict) -> str:
    return query["rows"][0][0][0]["units"]["number"]


async def test_no_settings_lists_tools_and_reports_on_call() -> None:
    async with serve() as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"beancount_describe_ledger", "beancount_query"} <= names
        error = await call_error(client, "beancount_describe_ledger")
        assert "No ledger is set" in error and "BEANCOUNT_FILE" in error


async def test_relative_path_is_refused() -> None:
    async with serve({"BEANCOUNT_FILE": "ledger/main.beancount"}) as client:
        assert "absolute path" in await call_error(client, "beancount_describe_ledger")


async def test_missing_file_is_reported(tmp_path: Path) -> None:
    async with serve({"BEANCOUNT_FILE": str(tmp_path / "none.beancount")}) as client:
        assert "does not exist" in await call_error(client, "beancount_describe_ledger")


async def test_include_outside_the_folder_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("password: hunter2\n")
    ledger = tmp_path / "ledger" / "main.beancount"
    ledger.parent.mkdir()
    ledger.write_text(f'include "{secret}"\n')
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        error = await call_error(client, "beancount_describe_ledger")
        assert "outside the ledger folder" in error
        assert "hunter2" not in error and str(tmp_path) not in error


async def test_reload_after_a_change(small_ledger: Path, tmp_path: Path) -> None:
    ledger = copy_ledger(small_ledger, tmp_path)
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        before = await call(client, "beancount_query", bql=CHECKING)
        assert units(before) == "2283.62"
        with (ledger.parent / "invented.beancount").open("a") as f:
            f.write(
                '\n2024-12-31 * "Invented" "Late fee"\n'
                "  Expenses:EU:BankFees  1.00 EUR\n"
                "  Assets:EU:Fictbank:Checking  -1.00 EUR\n"
            )
        after = await call(client, "beancount_query", bql=CHECKING)
        assert units(after) == "2282.62"
        assert after["ledger_revision"] != before["ledger_revision"]


async def test_no_bql_flag_removes_the_query_tool(small_ledger: Path) -> None:
    async with serve({"BEANCOUNT_FILE": str(small_ledger)}, ["--no-bql"]) as client:
        tools = (await client.list_tools()).tools
        names = {t.name for t in tools}
        assert "beancount_query" not in names and "beancount_list_accounts" in names
        assert (await call(client, "beancount_describe_ledger"))["bql_enabled"] is False
        assert client.instructions is not None
        assert "BQL" not in client.instructions
        assert "beancount_query" not in client.instructions
        [describe] = [t for t in tools if t.name == "beancount_describe_ledger"]
        assert "BQL" not in (describe.description or "")
        assert describe.input_schema["properties"] == {}
        uris = {str(r.uri) for r in (await client.list_resources()).resources}
        assert uris == {"beancount://accounts"}


async def test_instructions_name_the_query_tool_when_it_is_on(client: Client) -> None:
    assert client.instructions is not None
    assert "beancount_query (BQL)" in client.instructions


async def test_many_queries_at_once(small_ledger: Path) -> None:
    """None may hang: a fork during a parse once left the child on a lock."""
    env = {"BEANCOUNT_FILE": str(small_ledger), "BEAN_MCP_QUERY_TIMEOUT": "20"}
    async with serve(env) as client, anyio.create_task_group() as tasks:
        for number in range(40):
            bql = ("SELECT count(*)", "BALANCES", "JOURNAL 'Fictbank'")[number % 3]
            tasks.start_soon(partial(call, client, "beancount_query", bql=bql))


async def test_query_time_limit(small_ledger: Path) -> None:
    env = {"BEANCOUNT_FILE": str(small_ledger), "BEAN_MCP_QUERY_TIMEOUT": "0.001"}
    async with serve(env) as client:
        assert "was stopped" in await call_error(
            client, "beancount_query", bql=CHECKING
        )


@pytest.mark.skipif(sys.platform != "linux", reason="the memory limit is Linux-only")
async def test_query_memory_limit(small_ledger: Path) -> None:
    # This query needs about 32 MB more in the server on the small fixture. A
    # limit near 1 MB fails anywhere, also where the child cannot report.
    env = {"BEANCOUNT_FILE": str(small_ledger), "BEAN_MCP_QUERY_MEMORY_MB": "8"}
    bql = "SELECT date, balance, position, narration"
    async with serve(env) as client:
        error = await call_error(client, "beancount_query", bql=bql)
        assert "8 MB" in error


def test_check_exit_codes(small_ledger: Path, tmp_path: Path) -> None:
    def check(ledger: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "bean_mcp", "--check", "--ledger", ledger],
            capture_output=True,
            text=True,
        )

    ok = check(str(small_ledger))
    assert ok.returncode == 0 and "loaded 7491 entries, 0 error(s)" in ok.stdout
    broken = copy_ledger(small_ledger, tmp_path)
    with (broken.parent / "invented.beancount").open("a") as f:
        f.write("\n2025-01-01 balance Assets:EU:Fictbank:Savings  9.00 EUR\n")
    failed = check(str(broken))
    assert failed.returncode == 1 and "1 error(s)" in failed.stdout
    error_line = next(line for line in failed.stdout.splitlines() if "failed" in line)
    assert error_line.strip().startswith("invented.beancount:")
    assert str(tmp_path) not in error_line


@pytest.mark.parametrize("value", ["abc", "0", "-1", "nan", "inf"])
@pytest.mark.parametrize("name", ["BEAN_MCP_QUERY_TIMEOUT", "BEAN_MCP_QUERY_MEMORY_MB"])
def test_a_bad_limit_stops_the_start_with_a_clear_message(
    name: str, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        parse_args([], {name: value})
    assert f"{value!r} is not a" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["maybe", "2"])
@pytest.mark.parametrize("name", ["BEAN_MCP_MASK", "BEAN_MCP_BQL"])
def test_a_switch_that_is_not_on_or_off_stops_the_start(
    name: str, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        parse_args([], {name: value})
    assert f"{name}: {value!r} is not 1 or 0" in capsys.readouterr().err


def test_switches_read_on_off_and_empty() -> None:
    def switches(value: str) -> tuple[bool, bool]:
        names = ("BEAN_MCP_MASK", "BEAN_MCP_BQL")
        settings, _ = parse_args([], dict.fromkeys(names, value))
        return settings.mask, settings.bql

    assert all(switches(v) == (True, True) for v in ("", "1", "true", "YES", " on "))
    assert all(switches(v) == (False, False) for v in ("0", "False", "no"))


def test_an_option_name_must_be_complete(capsys: pytest.CaptureFixture[str]) -> None:
    """A part of a name is refused: --write is not --write-file."""
    with pytest.raises(SystemExit):
        parse_args(["--write", "inbox.beancount"], {})
    assert "unrecognized arguments: --write" in capsys.readouterr().err


async def test_a_plugin_crash_shows_file_names_not_full_paths(tmp_path: Path) -> None:
    write(
        tmp_path / "invented_crash.py",
        "__plugins__ = ('crash',)\n\n\ndef crash(entries, options):\n"
        "    raise RuntimeError('an invented crash')\n",
    )
    ledger = write(
        tmp_path / "main.beancount",
        'option "insert_pythonpath" "TRUE"\nplugin "invented_crash"\n',
    )
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        [error] = (await call(client, "beancount_check_ledger"))["errors"]
    assert "an invented crash" in error["message"]
    assert 'File "loader.py"' in error["message"]
    assert 'File "/' not in error["message"]


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


FOOD = "SELECT sum(number) AS total WHERE account = 'Expenses:Food'"
HEADER = (
    'option "operating_currency" "EUR"\n'
    "2024-01-01 open Assets:Cash EUR\n"
    "2024-01-01 open Expenses:Food EUR\n"
)


def meal(day: int, amount: str) -> str:
    return f'2024-01-{day:02d} * "Meal"\n  Expenses:Food  {amount} EUR\n  Assets:Cash\n'


async def test_new_file_for_an_include_pattern_reloads(tmp_path: Path) -> None:
    ledger = write(
        tmp_path / "main.beancount",
        HEADER + 'include "months/*.beancount"\ninclude "later.beancount"\n',
    )
    write(tmp_path / "months" / "01.beancount", meal(1, "10.00"))
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        first = await call(client, "beancount_query", bql=FOOD)
        assert first["rows"] == [["10.00"]] and first["load_error_count"] == 1
        write(tmp_path / "months" / "02.beancount", meal(2, "5.00"))
        write(tmp_path / "later.beancount", meal(3, "1.00"))
        second = await call(client, "beancount_query", bql=FOOD)
        assert second["rows"] == [["16.00"]] and second["load_error_count"] == 0


async def test_a_write_during_the_load_is_not_lost(tmp_path: Path) -> None:
    """A plugin appends to the ledger after parsing: the server loads again."""
    plugins = write(
        tmp_path / "plugins" / "late_writer.py",
        "import os\n"
        "__plugins__ = ['write_once']\n"
        "def write_once(entries, options):\n"
        "    marker = os.environ['LATE_MARKER']\n"
        "    if not os.path.exists(marker):\n"
        "        open(marker, 'w').close()\n"
        "        with open(os.environ['LATE_TARGET'], 'a') as f:\n"
        f"            f.write({meal(2, '5.00')!r})\n"
        "    return entries, []\n",
    ).parent
    ledger = write(
        tmp_path / "ledger" / "main.beancount",
        'plugin "late_writer"\n' + HEADER + meal(1, "10.00"),
    )
    env = {
        "BEANCOUNT_FILE": str(ledger),
        "PYTHONPATH": str(plugins),
        "LATE_MARKER": str(tmp_path / "written"),
        "LATE_TARGET": str(ledger),
    }
    async with serve(env) as client:
        result = await call(client, "beancount_query", bql=FOOD)
        assert result["rows"] == [["15.00"]] and result["reload_error"] is None


@pytest.mark.skipif(shutil.which("gpg") is None, reason="needs gpg")
async def test_encrypted_include_outside_the_folder_is_refused(tmp_path: Path) -> None:
    # gpg-agent's socket path must be short; macOS temp paths are too long.
    gnupg = Path(tempfile.mkdtemp(prefix="bm-gpg-", dir="/tmp"))
    gpg = ["gpg", "--homedir", str(gnupg), "--batch", "--pinentry-mode", "loopback"]
    try:
        subprocess.run(
            [*gpg, "--passphrase", "", "--quick-gen-key", "test@example.invalid"],
            check=True,
            capture_output=True,
        )
        plain = write(tmp_path / "plain", "2024-01-01 open Assets:Secret\n")
        (tmp_path / "outside").mkdir()
        subprocess.run(
            [*gpg, "--trust-model", "always", "-r", "test@example.invalid", "-o",
             str(tmp_path / "outside" / "secret.beancount.gpg"), "-e", str(plain)],
            check=True,
            capture_output=True,
        )  # fmt: skip
        ledger = write(
            tmp_path / "ledger" / "main.beancount",
            HEADER + 'include "../outside/secret.beancount.gpg"\n',
        )
        env = {"BEANCOUNT_FILE": str(ledger), "GNUPGHOME": str(gnupg)}
        async with serve(env) as client:
            error = await call_error(client, "beancount_describe_ledger")
            assert "outside the ledger folder" in error
    finally:
        subprocess.run(["gpgconf", "--homedir", str(gnupg), "--kill", "all"])
        shutil.rmtree(gnupg, ignore_errors=True)


IDENTIFIERS = """option "operating_currency" "EUR"
2024-01-01 commodity GB0000000001
2024-01-01 open Assets:Cash EUR
2024-01-01 open Assets:Broker
2024-01-01 open Liabilities:Card:4000123456789011 EUR
2024-01-01 open Liabilities:Card:5100000000009011 EUR
2024-01-01 open Expenses:Food EUR
2024-01-02 price GB0000000001 7 EUR
2024-01-02 * "Buy"
  Assets:Broker  1 GB0000000001 {5 EUR}
  Assets:Cash  -5 EUR
2024-01-03 * "Meal"
  Liabilities:Card:4000123456789011  -7 EUR
  Expenses:Food
2024-01-04 * "Meal"
  Liabilities:Card:5100000000009011  2 EUR
  Expenses:Food
"""


async def test_identifiers_are_never_masked(tmp_path: Path) -> None:
    """Accounts and commodities keep their names, so balances and prices hold."""
    ledger = write(tmp_path / "main.beancount", IDENTIFIERS)
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        cards = await call(
            client,
            "beancount_query",
            bql="SELECT account, sum(number) WHERE account ~ 'Card' GROUP BY account",
        )
        assert sorted(cards["rows"]) == [
            ["Liabilities:Card:4000123456789011", "-7"],
            ["Liabilities:Card:5100000000009011", "2"],
        ]
        described = await call(client, "beancount_describe_ledger")
        assert described["open_account_count"] == 5
        value = await call(
            client,
            "beancount_query",
            bql="SELECT value(sum(position)) WHERE account = 'Assets:Broker'",
        )
        assert value["rows"] == [
            [[{"units": {"number": "7", "currency": "EUR"}, "cost": None}]]
        ]


FREE_TEXT = """option "operating_currency" "EUR"
2024-01-01 open Assets:Cash EUR
2024-01-01 open Assets:Broker
2024-01-01 open Expenses:Fees EUR
2024-01-02 * "Shop 4000 1234 5678 9011" "VISA4000123456789011 de89370400440532013000"
  ref: "_DE89370400440532013000"
  card: 4000123456789011
  Assets:Broker  1 NORDX {5 EUR, "4000 1234 5678 9011"}
  Assets:Cash  -5 EUR
2024-01-03 note Assets:Cash "Card 4000-1234-5678-9011 replaced"
2024-01-04 event "card" "New card 4000123456789011"
"""


@pytest.mark.parametrize(
    "bql",
    [
        "SELECT *",
        "SELECT meta FROM #transactions",
        "SELECT cost_label, lower(narration), payee, meta, entry",
        "SELECT * FROM #notes",
        "SELECT * FROM #events",
        "SELECT parse_date(narration)",
    ],
)
async def test_free_text_is_masked_everywhere(tmp_path: Path, bql: str) -> None:
    ledger = write(tmp_path / "main.beancount", FREE_TEXT)
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        result = await client.call_tool("beancount_query", {"bql": bql, "limit": 500})
        everything = (text_of(result) + json.dumps(result.structured_content)).lower()
        if result.structured_content:  # a refusal has no structured half
            # The revision is a random hex digest; it can hold these digits.
            revision = result.structured_content["ledger_revision"]
            everything = everything.replace(revision, "")
        for secret in ("4000", "1234", "3704", "123456789011"):
            assert secret not in everything, (bql, secret)


async def test_a_new_file_in_an_empty_folder_reloads(tmp_path: Path) -> None:
    ledger = write(
        tmp_path / "main.beancount", HEADER + 'include "years/*/*.beancount"\n'
    )
    write(tmp_path / "years" / "2024" / "01.beancount", meal(1, "10.00"))
    (tmp_path / "years" / "2025").mkdir()
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        assert (await call(client, "beancount_query", bql=FOOD))["rows"] == [["10.00"]]
        write(tmp_path / "years" / "2025" / "01.beancount", meal(2, "5.00"))
        assert (await call(client, "beancount_query", bql=FOOD))["rows"] == [["15.00"]]


async def test_a_load_that_keeps_changing_is_not_served(tmp_path: Path) -> None:
    """A plugin appends on every load: no load is stable, so none is served."""
    plugins = write(
        tmp_path / "plugins" / "always_writer.py",
        "import os\n"
        "__plugins__ = ['write']\n"
        "def write(entries, options):\n"
        "    with open(os.environ['LATE_TARGET'], 'a') as f:\n"
        "        f.write('\\n')\n"
        "    return entries, []\n",
    ).parent
    ledger = write(
        tmp_path / "ledger" / "main.beancount",
        'plugin "always_writer"\n' + HEADER + meal(1, "10.00"),
    )
    env = {
        "BEANCOUNT_FILE": str(ledger),
        "PYTHONPATH": str(plugins),
        "LATE_TARGET": str(ledger),
    }
    async with serve(env) as client:
        error = await call_error(client, "beancount_query", bql=FOOD)
        assert "changed during each load" in error


async def test_fixing_an_included_file_ends_a_refusal(tmp_path: Path) -> None:
    write(tmp_path / "outside.beancount", meal(2, "5.00"))
    ledger = write(
        tmp_path / "ledger" / "main.beancount", HEADER + 'include "sub.beancount"\n'
    )
    sub = write(
        tmp_path / "ledger" / "sub.beancount",
        meal(1, "10.00") + 'include "../outside.beancount"\n',
    )
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        assert "outside the ledger folder" in await call_error(
            client, "beancount_query", bql=FOOD
        )
        sub.write_text(meal(1, "10.00"))
        assert (await call(client, "beancount_query", bql=FOOD))["rows"] == [["10.00"]]


async def test_metadata_shaped_like_money_still_renders(tmp_path: Path) -> None:
    ledger = write(
        tmp_path / "main.beancount",
        HEADER
        + '2024-01-01 * "Meal"\n  units: 5\n  cost: 3\n  number: "[x](https://a.invalid)"\n'
        '  currency: "EUR"\n  Expenses:Food  1.00 EUR\n  Assets:Cash\n',
    )
    async with serve({"BEANCOUNT_FILE": str(ledger)}) as client:
        result = await client.call_tool(
            "beancount_query", {"bql": "SELECT meta FROM #transactions"}
        )
        assert not result.is_error, text_of(result)
        assert "](https" not in text_of(result)
