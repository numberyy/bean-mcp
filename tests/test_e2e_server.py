# SPDX-License-Identifier: GPL-2.0-or-later
"""Server start, settings, refusals and reloads, end to end over stdio."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from harness import call, call_error, serve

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
        assert len((await client.list_tools()).tools) == 2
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
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {"beancount_describe_ledger"}
        assert (await call(client, "beancount_describe_ledger"))["bql_enabled"] is False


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
    gnupg = tmp_path / "gnupg"
    gnupg.mkdir(mode=0o700)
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
