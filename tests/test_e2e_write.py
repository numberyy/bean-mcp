# SPDX-License-Identifier: GPL-2.0-or-later
"""The write tools over stdio, on copies of an invented ledger."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from harness import call, call_error, call_text, serve
from mcp import Client
from test_write import INBOX, folder_state, lunch, make

pytestmark = pytest.mark.anyio

PREVIEW, ADD = "beancount_preview_entries", "beancount_add_entries"


@asynccontextmanager
async def serve_write(
    target: Path, write_file: str = "inbox.beancount"
) -> AsyncIterator[Client]:
    env = {
        "BEANCOUNT_FILE": str(target.parent / "main.beancount"),
        "BEAN_MCP_WRITE": "1",
        "BEAN_MCP_WRITE_FILE": write_file,
    }
    async with serve(env) as client:
        yield client


async def test_write_tools_are_off_by_default(client: Client) -> None:
    names = {t.name for t in (await client.list_tools()).tools}
    assert not names & {PREVIEW, ADD}
    assert "Read-only" in (client.instructions or "")
    assert ADD not in (client.instructions or "")


async def test_the_plugin_options_at_rest_keep_the_tools_off(tmp_path: Path) -> None:
    """What Claude Code sends when the user sets only the ledger."""
    target, _ = make(tmp_path)
    env = {
        "BEANCOUNT_FILE": str(target.parent / "main.beancount"),
        "BEAN_MCP_WRITE": "false",
        "BEAN_MCP_WRITE_FILE": "",
    }
    async with serve(env) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names and not names & {PREVIEW, ADD}


async def test_the_add_tool_asks_the_user_and_says_it_writes(tmp_path: Path) -> None:
    target, _ = make(tmp_path)
    async with serve_write(target) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        instructions = client.instructions or ""
    assert tools[ADD].meta == {"anthropic/requiresUserInteraction": True}
    hints = tools[ADD].annotations
    assert hints is not None
    assert hints.read_only_hint is False and hints.destructive_hint is True
    assert hints.idempotent_hint is False
    preview_hints = tools[PREVIEW].annotations
    assert preview_hints is not None and preview_hints.read_only_hint is True
    assert "Read-only" not in instructions and ADD in instructions


async def test_preview_then_add_with_the_markdown_half_only(tmp_path: Path) -> None:
    """Some clients show the model only the text half: it must be enough."""
    target, _ = make(tmp_path)
    before = folder_state(target.parent)
    async with serve_write(target) as client:
        shown = await call_text(client, PREVIEW, entries=[lunch()])
        assert folder_state(target.parent) == before
        text = re.findall(r"```beancount\n(.*?)\n```", shown, re.DOTALL)[0]
        digest = re.findall(r"with digest ([0-9a-f]{64})", shown)[0]
        assert "| Assets:Bank:Checking | -12.34 EUR |" in shown
        assert "| Expenses:Food | 12.34 EUR |" in shown
        added = await call(client, ADD, text=text, digest=digest)
        assert target.read_text() == f"{INBOX}\n{text}\n"
        assert added["file"] == "inbox.beancount"
        assert target.read_text().splitlines()[added["line"] - 1] in text
        found = await call(client, "beancount_search_transactions", narration="Lunch")
        assert [t["entry_id"] for t in found["transactions"]] == added["entry_ids"]
        assert found["ledger_revision"] == added["ledger_revision"]

        error = await call_error(client, ADD, text=text, digest=digest)
        assert "preview" in error
        again = await call(client, PREVIEW, entries=[lunch()])
        assert again["duplicates"] == added["entry_ids"]
        assert target.read_text() == f"{INBOX}\n{text}\n"


async def test_an_entry_that_breaks_the_ledger_gets_no_digest(tmp_path: Path) -> None:
    target, _ = make(tmp_path)
    bad = lunch()
    bad["postings"][1]["account"] = "Expenses:Unknown"
    async with serve_write(target) as client:
        preview = await call(client, PREVIEW, entries=[bad])
        shown = await call_text(client, PREVIEW, entries=[bad])
        error = await call_error(client, ADD, text=preview["text"], digest="0" * 64)
    assert preview["digest"] is None and preview["new_error_count"] == 1
    assert preview["new_errors"][0]["line"] == preview["line"]
    assert "cannot be added" in shown and "Expenses:Unknown" in shown
    assert "digest does not match" in error
    assert target.read_text() == INBOX


async def test_existing_text_comes_out_masked(tmp_path: Path) -> None:
    iban = "DE00123456789012345678"
    inbox = INBOX + (
        f'\n2024-03-05 * "Transfer {iban}"\n'
        "  Assets:Bank:Checking  -12.34 EUR\n  Expenses:Food  12.34 EUR\n"
    )
    plugin = 'plugin "beancount.plugins.noduplicates"'
    target, _ = make(tmp_path, plugins=plugin, inbox=inbox)
    async with serve_write(target) as client:
        entry = lunch(narration=f"Transfer {iban}")
        preview = await call(client, PREVIEW, entries=[entry])
    [error] = preview["new_errors"]
    assert iban not in error["message"] and "[masked …5678]" in error["message"]
    assert str(tmp_path) not in error["message"]
    assert iban in preview["text"]  # the user must see what would be written
    assert len(preview["duplicates"]) == 1


@pytest.mark.parametrize(
    ("write_file", "message"),
    [
        ("", "Set BEAN_MCP_WRITE_FILE"),
        ("main.beancount", "is the main ledger file"),
        ("missing.beancount", "does not include the write file"),
        ("../outside.beancount", "not in the ledger folder"),
    ],
)
async def test_a_wrong_write_file_says_what_to_fix(
    tmp_path: Path, write_file: str, message: str
) -> None:
    target, _ = make(tmp_path)
    async with serve_write(target, write_file) as client:
        assert message in await call_error(client, PREVIEW, entries=[lunch()])
        assert (await call(client, "beancount_check_ledger"))["total_rows"] == 0


async def test_input_errors_are_refused_before_any_work(tmp_path: Path) -> None:
    target, _ = make(tmp_path)
    async with serve_write(target) as client:
        error = await call_error(client, PREVIEW, entries=[lunch(amount_total="1")])
        assert "amount_total" in error
        error = await call_error(client, PREVIEW, entries=[{"type": "custom"}])
        assert "transaction" in error
        assert "at most 20" in await call_error(client, PREVIEW, entries=[lunch()] * 21)
        assert "at least 1" in await call_error(client, PREVIEW, entries=[])
