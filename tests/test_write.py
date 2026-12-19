# SPDX-License-Identifier: GPL-2.0-or-later
"""The write core: preview and add on copies of invented ledgers.

These call the core directly; test_e2e_write.py calls the tools. Each test
writes its own copy; none writes the shared small fixture.
"""

import datetime
import fcntl
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from beancount.core import data

from bean_mcp import ledger as ledger_module
from bean_mcp import write as write_module
from bean_mcp.entries import ENTRIES, MAX_ENTRIES, WriteRefused, parse
from bean_mcp.ledger import Ledger, load_raw
from bean_mcp.write import Writer

MAIN = """option "operating_currency" "EUR"
include "inbox.beancount"
{plugins}
2024-01-01 open Assets:Bank:Checking EUR
2024-01-01 open Assets:Broker:Cash EUR
2024-01-01 open Assets:Broker:Fund FUND
2024-01-01 open Expenses:Food EUR
2024-01-01 open Income:Gains EUR
2024-01-01 open Equity:Opening EUR
2024-01-01 commodity FUND

2024-01-02 * "Opening"
  Assets:Bank:Checking  1000.00 EUR
  Assets:Broker:Cash    1000.00 EUR
  Equity:Opening

2024-02-01 balance Assets:Bank:Checking  1000.00 EUR
"""
INBOX = """; New entries go here.
2024-03-01 * "Buy"
  Assets:Broker:Fund  10 FUND {50.00 EUR}
  Assets:Broker:Cash  -500.00 EUR
"""


def make(tmp_path: Path, plugins: str = "", inbox: str = INBOX) -> tuple[Path, Writer]:
    folder = tmp_path / "ledger"
    folder.mkdir()
    main = folder / "main.beancount"
    main.write_text(MAIN.format(plugins=plugins))
    target = folder / "inbox.beancount"
    target.write_text(inbox)
    return target, Writer(Ledger(main), target)


def lunch(day: str = "2024-03-05", amount: str = "12.34", **fields: Any) -> dict:
    return {
        "type": "transaction",
        "date": day,
        "narration": "Lunch",
        "postings": [
            {"account": "Assets:Bank:Checking", "units": money(f"-{amount}")},
            {"account": "Expenses:Food"},
        ],
        **fields,
    }


def money(number: str, currency: str = "EUR") -> dict:
    return {"number": number, "currency": currency}


def entries(*raw: dict) -> list:
    return ENTRIES.validate_python(list(raw))


def folder_state(folder: Path) -> list[tuple[str, bytes, int]]:
    return sorted(
        (p.name, p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()
    )


# -- preview -------------------------------------------------------------------


def test_preview_writes_nothing_and_gives_text_and_digest(tmp_path: Path) -> None:
    target, writer = make(tmp_path)
    before = folder_state(target.parent)
    preview = writer.preview(entries(lunch()))
    assert folder_state(target.parent) == before
    assert preview.file == "inbox.beancount"
    assert preview.text.startswith('2024-03-05 * "Lunch"\n')
    assert preview.new_errors == []
    assert preview.digest


HOSTILE = [
    'quote " inside',
    'newline\ninclude "evil.beancount"',
    "backslash \\ end\\",
    'option "title" "pwned"',
    '\nplugin "os"\n',
    "tab\there",
    '"; 2020-01-01 open Assets:Evil',
    "unicode \u2713 \u20b9",
    "\r\n2020-01-01 price X 1 USD",
    '\\"\n2020-01-01 open Assets:Evil2\n"',
]


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_stays_inside_its_string(tmp_path: Path, text: str) -> None:
    _, writer = make(tmp_path)
    preview = writer.preview(
        entries(lunch(payee=text, narration=text, meta={"memo": text}))
    )
    (entry,) = parse(preview.text)
    assert isinstance(entry, data.Transaction)
    assert (entry.payee, entry.narration, entry.meta["memo"]) == (text, text, text)
    assert preview.digest


def test_hostile_text_is_appended_as_one_entry(tmp_path: Path) -> None:
    target, writer = make(tmp_path)
    text = HOSTILE[-1]
    preview = writer.preview(entries(lunch(narration=text)))
    writer.add(preview.text, preview.digest or "")
    raw = load_raw(target.parent / "main.beancount")
    assert [e.narration for e in raw.entries if isinstance(e, data.Transaction)][
        -1
    ] == text
    assert not [
        e for e in raw.entries if isinstance(e, data.Open) and "Evil" in e.account
    ]


@pytest.mark.parametrize("comment", ['a "quoted" note', "back\\slash"])
def test_a_note_with_a_quote_or_backslash_is_refused(
    tmp_path: Path, comment: str
) -> None:
    _, writer = make(tmp_path)
    note = {"type": "note", "date": "2024-03-05", "account": "Assets:Bank:Checking"}
    with pytest.raises(WriteRefused, match="double quote or a backslash"):
        writer.preview(entries({**note, "comment": comment}))


@pytest.mark.parametrize(
    "posting",
    [
        {"account": "Assets:Bank:Check ing", "units": money("-1.00")},
        {"account": "assets:bank", "units": money("-1.00")},
        {"account": "Assets:Bank:Checking", "units": money("-1.00", "eur")},
        {"account": "Assets:Bank:Checking", "units": money("-1.00", "E U R")},
    ],
)
def test_bad_accounts_and_currencies_are_refused(tmp_path: Path, posting: dict) -> None:
    _, writer = make(tmp_path)
    raw = lunch()
    raw["postings"][0] = posting
    with pytest.raises(WriteRefused):
        writer.preview(entries(raw))


@pytest.mark.parametrize("fields", [{"tags": ["a b"]}, {"links": ["x^y z"]}])
def test_bad_tags_and_links_are_refused(tmp_path: Path, fields: dict) -> None:
    _, writer = make(tmp_path)
    with pytest.raises(WriteRefused):
        writer.preview(entries(lunch(**fields)))


@pytest.mark.parametrize("key", ["x", "Memo", "__x", "filename", "lineno", "a b"])
def test_bad_metadata_keys_are_refused(key: str) -> None:
    with pytest.raises(ValueError):
        entries(lunch(meta={key: "v"}))


def test_metadata_values_keep_their_type(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    meta = {
        "memo": "2024-01-01",
        "due": {"date": "2024-04-01"},
        "rate": {"number": "1.50"},
        "paid": True,
    }
    preview = writer.preview(entries(lunch(meta=meta)))
    (entry,) = parse(preview.text)
    assert entry.meta["memo"] == "2024-01-01"
    assert entry.meta["due"] == datetime.date(2024, 4, 1)
    assert str(entry.meta["rate"]) == "1.50"
    assert entry.meta["paid"] is True


def test_an_unknown_account_is_a_new_error(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    raw = lunch()
    raw["postings"][1]["account"] = "Expenses:Unknown"
    preview = writer.preview(entries(raw))
    assert preview.digest is None
    assert [e.file for e in preview.new_errors] == ["inbox.beancount"]
    assert "Expenses:Unknown" in preview.new_errors[0].message


def test_an_open_in_the_same_batch_makes_the_account_known(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    raw = lunch()
    raw["postings"][1]["account"] = "Expenses:New"
    opening = {"type": "open", "date": "2024-03-01", "account": "Expenses:New"}
    preview = writer.preview(entries(raw, opening))
    assert preview.new_errors == []
    assert preview.text.startswith("2024-03-01 open Expenses:New")


def test_cost_empty_cost_price_and_a_posting_with_no_units(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    buy = {
        "type": "transaction",
        "date": "2024-03-10",
        "narration": "Buy more",
        "postings": [
            {
                "account": "Assets:Broker:Fund",
                "units": money("2", "FUND"),
                "cost": {"number": "55.00", "currency": "EUR", "date": "2024-03-10"},
                "price": money("55.00"),
            },
            {"account": "Assets:Broker:Cash"},
        ],
    }
    sell = {
        "type": "transaction",
        "date": "2024-04-01",
        "narration": "Sell the first lot",
        "postings": [
            {
                "account": "Assets:Broker:Fund",
                "units": money("-10", "FUND"),
                "cost": {"date": "2024-03-01"},
                "price": money("60.00"),
            },
            {"account": "Assets:Broker:Cash", "units": money("600.00")},
            {"account": "Income:Gains"},
        ],
    }
    price = {"type": "price", "date": "2024-04-01", "currency": "FUND"}
    balance = {"type": "balance", "date": "2024-04-02", "account": "Assets:Broker:Cash"}
    preview = writer.preview(
        entries(
            buy,
            sell,
            {**price, "amount": money("60.00")},
            {**balance, "amount": money("990.00")},
        )
    )
    assert preview.new_errors == []
    assert "{55.00 EUR, 2024-03-10} @ 55.00 EUR" in preview.text
    assert "{2024-03-01} @ 60.00 EUR" in preview.text
    added = writer.add(preview.text, preview.digest or "")
    assert len(added.entry_ids) == 4


def test_same_day_order_uses_the_line_after_the_append(tmp_path: Path) -> None:
    """Beancount orders entries of one day by line. In memory, the text starts
    at line 1 unless it is moved; here line 1 would come before the buy."""
    _, writer = make(tmp_path)
    sell = {
        "type": "transaction",
        "date": "2024-03-01",
        "narration": "Sell on the day of the buy",
        "postings": [
            {
                "account": "Assets:Broker:Fund",
                "units": money("-10", "FUND"),
                "cost": {},
            },
            {"account": "Assets:Broker:Cash"},
        ],
    }
    preview = writer.preview(entries(sell))
    assert preview.new_errors == []
    writer.add(preview.text, preview.digest or "")


def test_same_day_order_across_files_matches_a_real_append(
    small_ledger: Path, tmp_path: Path
) -> None:
    """A sell in invented.beancount of a lot bought the same day in the main
    file: line numbers compare across files, so the sell comes first. The
    preview must show the errors that a real append gives."""
    folder = tmp_path / "small"
    shutil.copytree(small_ledger.parent, folder)
    main, target = folder / "main.beancount", folder / "invented.beancount"
    baseline = load_raw(main)
    buy, units, account = next(
        (e, p.units, p.account)
        for e in baseline.entries
        if isinstance(e, data.Transaction) and e.meta["filename"] == str(main)
        for p in e.postings
        if p.cost and p.units and p.units.number and p.units.number > 0
    )
    sell = {
        "type": "transaction",
        "date": buy.date.isoformat(),
        "narration": "Same-day sell",
        "postings": [
            {
                "account": account,
                "units": money(f"-{units.number}", units.currency),
                "cost": {},
            },
            {"account": "Assets:US:ETrade:Cash"},
        ],
    }
    preview = Writer(Ledger(main), target).preview(entries(sell))
    assert preview.new_errors
    old = target.read_bytes()
    target.write_bytes(old + b"\n" + preview.text.encode())
    appended = load_raw(main)
    real = sorted(r.message for r in appended.error_records)
    assert len(real) == len(baseline.error_records) + len(preview.new_errors)
    assert sorted(e.message for e in preview.new_errors) == real


def test_one_bad_entry_refuses_the_whole_batch(tmp_path: Path) -> None:
    target, writer = make(tmp_path)
    note = {"type": "note", "date": "2024-03-05", "account": "Assets:Bank:Checking"}
    with pytest.raises(WriteRefused, match="Entry 2"):
        writer.preview(entries(lunch(), {**note, "comment": 'say "hi"'}))
    bad = lunch()
    bad["postings"][1]["account"] = "Expenses:Unknown"
    preview = writer.preview(entries(lunch(), bad))
    assert preview.digest is None
    with pytest.raises(ValueError):
        entries(*[lunch()] * (MAX_ENTRIES + 1))
    assert target.read_text() == INBOX


def test_errors_on_existing_entries_come_out_masked(tmp_path: Path) -> None:
    _, writer = make(tmp_path, plugins='plugin "beancount.plugins.noduplicates"')
    iban = "DE00123456789012345678"
    first = writer.preview(entries(lunch(narration=f"Transfer {iban}")))
    writer.add(first.text, first.digest or "")
    again = writer.preview(entries(lunch(narration=f"Transfer {iban}")))
    assert again.digest is None
    (error,) = again.new_errors
    assert "Duplicate entry" in error.message
    assert iban not in error.message
    assert "[masked …5678]" in error.message
    assert str(tmp_path) not in error.message


def test_the_balance_change_uses_the_booked_entries(tmp_path: Path) -> None:
    """Units that Beancount fills in count; a price that a plugin adds does not."""
    _, writer = make(tmp_path, plugins='plugin "beancount.plugins.implicit_prices"')
    buy = {
        "type": "transaction",
        "date": "2024-03-06",
        "postings": [
            {
                "account": "Assets:Broker:Fund",
                "units": money("2", "FUND"),
                "cost": {"number": "60.00", "currency": "EUR"},
            },
            {"account": "Assets:Broker:Cash"},
        ],
    }
    preview = writer.preview(entries(buy, lunch(), lunch()))
    assert {
        c.account: [(m.number, m.currency) for m in c.amounts]
        for c in preview.balance_changes
    } == {
        "Assets:Bank:Checking": [("-24.68", "EUR")],
        "Assets:Broker:Cash": [("-120.00", "EUR")],
        "Assets:Broker:Fund": [("2", "FUND")],
        "Expenses:Food": [("24.68", "EUR")],
    }
    assert preview.duplicates == []
    assert len(writer.add(preview.text, preview.digest or "").entry_ids) == 3


def test_a_duplicate_is_found_by_its_content(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    first = writer.preview(entries(lunch()))
    added = writer.add(first.text, first.digest or "")
    assert writer.preview(entries(lunch())).duplicates == added.entry_ids
    assert writer.preview(entries(lunch(amount="12.35"))).duplicates == []


def test_many_new_errors_are_counted_and_the_first_are_shown(tmp_path: Path) -> None:
    checks = "".join(
        f"\n2024-04-{day:02} balance Expenses:Food  0.00 EUR\n" for day in range(1, 31)
    )
    _, writer = make(tmp_path, inbox=INBOX + checks)
    preview = writer.preview(entries(lunch()))
    assert preview.new_error_count == 30
    assert len(preview.new_errors) == write_module.MAX_SHOWN_ERRORS
    assert preview.digest is None


# -- existing errors and the target --------------------------------------------


def test_an_existing_error_does_not_block_the_add(tmp_path: Path) -> None:
    broken = INBOX + "\n2024-03-02 balance Assets:Bank:Checking  1.00 EUR\n"
    _, writer = make(tmp_path, inbox=broken)
    assert writer._ledger.get().errors
    preview = writer.preview(entries(lunch()))
    assert preview.new_errors == []
    writer.add(preview.text, preview.digest or "")


def test_a_new_error_on_an_existing_entry_blocks_the_add(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    preview = writer.preview(entries(lunch(day="2024-01-20")))
    assert preview.digest is None
    (error,) = preview.new_errors
    assert (error.file, error.line) == ("main.beancount", 17)
    assert "Balance failed" in error.message


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("main.beancount", "is the main ledger file"),
        ("other.beancount", "does not include the write file"),
        ("../outside.beancount", "not in the ledger folder"),
    ],
)
def test_the_target_must_be_an_included_file_in_the_folder(
    tmp_path: Path, name: str, message: str
) -> None:
    target, _ = make(tmp_path)
    (target.parent / name).write_text("")
    writer = Writer(Ledger(target.parent / "main.beancount"), target.parent / name)
    with pytest.raises(WriteRefused, match=message):
        writer.preview(entries(lunch()))


def test_an_open_pushtag_at_the_end_of_the_target_is_refused(tmp_path: Path) -> None:
    _, writer = make(tmp_path, inbox=INBOX + "pushtag #trip\n")
    with pytest.raises(WriteRefused, match="pushtag"):
        writer.preview(entries(lunch()))


# -- digest --------------------------------------------------------------------


def test_the_digest_stops_a_changed_text_or_ledger_but_not_a_touch(
    tmp_path: Path,
) -> None:
    target, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))
    digest = preview.digest or ""
    other = preview.text.replace("12.34", "12.35")
    with pytest.raises(WriteRefused, match="digest does not match"):
        writer.add(other, digest)
    for forged in ["0" * 64, "é" * 64, ""]:
        with pytest.raises(WriteRefused, match="digest does not match"):
            writer.add(preview.text, forged)
    with pytest.raises(WriteRefused, match="digest does not match"):
        Writer(writer._ledger, target).add(preview.text, digest)  # a restart
    main = target.parent / "main.beancount"
    original = main.read_text()
    main.write_text(original + "\n")
    with pytest.raises(WriteRefused):
        writer.add(preview.text, digest)
    main.write_text(original)
    os.utime(target, ns=(1, 1))
    writer.add(preview.text, digest)


def test_an_add_writes_once_and_a_repeat_is_refused(tmp_path: Path) -> None:
    target, writer = make(tmp_path)
    old = target.read_bytes()
    preview = writer.preview(entries(lunch()))
    added = writer.add(preview.text, preview.digest or "")
    assert target.read_bytes() == old + b"\n" + preview.text.encode()
    with pytest.raises(WriteRefused):
        writer.add(preview.text, preview.digest or "")
    assert target.read_bytes() == old + b"\n" + preview.text.encode()
    snapshot = writer._ledger.get()
    assert added.ledger_revision == snapshot.revision
    (index,) = [snapshot.entry_index[i] for i in added.entry_ids]
    entry = snapshot.entries[index]
    assert isinstance(entry, data.Transaction)
    assert entry.narration == "Lunch"


def test_the_text_needs_its_digest_and_the_round_trip(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))
    for text in [
        preview.text + 'option "title" "x"\n',
        preview.text + '2024-03-05 custom "x" "y"\n',
        preview.text.replace("  Expenses", "      Expenses"),
    ]:
        with pytest.raises(WriteRefused):
            writer.add(text, preview.digest or "")


# -- the locked append ---------------------------------------------------------


def test_two_adds_at_the_same_time_one_goes_through(tmp_path: Path) -> None:
    target, writer = make(tmp_path)
    old = target.read_bytes()
    preview = writer.preview(entries(lunch()))
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(writer.add, preview.text, preview.digest or "") for _ in "ab"
        ]
    outcomes = [f.exception() for f in futures]
    assert sorted(type(o).__name__ for o in outcomes) == ["NoneType", "WriteRefused"]
    assert target.read_bytes() == old + b"\n" + preview.text.encode()


def test_a_change_while_the_add_waits_for_the_lock_refuses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))
    waiting = threading.Event()
    flock = fcntl.flock

    def flock_and_tell(fd: int, operation: int) -> None:
        if threading.current_thread() is not threading.main_thread():
            waiting.set()
        flock(fd, operation)

    monkeypatch.setattr(write_module.fcntl, "flock", flock_and_tell)
    folder = os.open(target.parent, os.O_RDONLY)
    flock(folder, fcntl.LOCK_EX)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(writer.add, preview.text, preview.digest or "")
        assert waiting.wait(30)
        with target.open("a") as f:
            f.write("; an editor saved this\n")
        os.close(folder)
        with pytest.raises(WriteRefused, match="changed"):
            future.result()
    assert target.read_text().endswith("; an editor saved this\n")


def test_a_stop_before_the_replace_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, writer = make(tmp_path)
    old = folder_state(target.parent)
    preview = writer.preview(entries(lunch()))

    def stop(*_: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(write_module.os, "replace", stop)
    with pytest.raises(KeyboardInterrupt):
        writer.add(preview.text, preview.digest or "")
    assert [(n, b) for n, b, _ in folder_state(target.parent)] == [
        (n, b) for n, b, _ in old
    ]


def test_a_failed_reload_puts_the_old_bytes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, writer = make(tmp_path)
    old = target.read_bytes()
    preview = writer.preview(entries(lunch()))
    load = ledger_module.load_snapshot
    calls = 0

    def fail_once(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("a plugin crashed")
        return load(*args)

    monkeypatch.setattr(ledger_module, "load_snapshot", fail_once)
    with pytest.raises(WriteRefused, match="The add was undone: the reload failed"):
        writer.add(preview.text, preview.digest or "")
    assert target.read_bytes() == old
    assert writer._ledger.get().reload_error is None


# An invented plugin that flags an entry only when it is read from the file, so
# the preview in memory cannot see the error that the reload finds.
PLUGIN = """from collections import namedtuple

InboxError = namedtuple("InboxError", "source message entry")
__plugins__ = ("check",)


def check(entries, options):
    return entries, [
        InboxError(e.meta, "flagged in the file", e)
        for e in entries
        if e.meta["filename"].endswith("inbox.beancount")
        and getattr(e, "narration", "") == "Flagged"
    ]
"""


def test_a_new_error_after_the_reload_puts_the_old_bytes_back(tmp_path: Path) -> None:
    plugins = 'option "insert_pythonpath" "TRUE"\nplugin "invented_inbox_check"'
    target, writer = make(tmp_path, plugins=plugins)
    (target.parent / "invented_inbox_check.py").write_text(PLUGIN)
    old = target.read_bytes()
    preview = writer.preview(entries(lunch(narration="Flagged")))
    assert preview.new_errors == []
    with pytest.raises(WriteRefused, match="undone: the reload shows 1 new ledger"):
        writer.add(preview.text, preview.digest or "")
    assert target.read_bytes() == old


def test_a_failed_reload_does_not_put_back_over_a_new_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))

    def edit_and_fail(*_: Any) -> Any:
        with target.open("a") as f:
            f.write("; saved during the reload\n")
        raise RuntimeError("a plugin crashed")

    monkeypatch.setattr(ledger_module, "load_snapshot", edit_and_fail)
    with pytest.raises(WriteRefused, match="old text was not put back"):
        writer.add(preview.text, preview.digest or "")
    assert preview.text in target.read_text()
    assert target.read_text().endswith("; saved during the reload\n")


def test_the_mode_and_extended_attributes_are_kept(tmp_path: Path) -> None:
    target, writer = make(tmp_path)
    target.chmod(0o640)
    xattrs = hasattr(os, "setxattr")  # Python has no xattr calls on macOS
    before = {}
    if xattrs:
        os.setxattr(target, "user.origin", b"invented")
        before = {n: os.getxattr(target, n) for n in os.listxattr(target)}
    preview = writer.preview(entries(lunch()))
    writer.add(preview.text, preview.digest or "")
    assert preview.text in target.read_text()
    assert target.stat().st_mode & 0o777 == 0o640
    if xattrs:
        assert {n: os.getxattr(target, n) for n in os.listxattr(target)} == before


def test_crlf_line_endings_are_kept(tmp_path: Path) -> None:
    inbox = INBOX.replace("\n", "\r\n")
    target, writer = make(tmp_path, inbox=inbox)
    preview = writer.preview(entries(lunch()))
    writer.add(preview.text, preview.digest or "")
    content = target.read_bytes()
    assert (
        content
        == inbox.encode() + b"\r\n" + preview.text.replace("\n", "\r\n").encode()
    )
    with pytest.raises(WriteRefused, match="line endings"):
        writer.preview(entries(lunch(narration="two\nlines")))


def test_a_symlink_target_is_written_at_the_real_file(tmp_path: Path) -> None:
    target, _ = make(tmp_path)
    link = target.parent / "link.beancount"
    link.symlink_to(target.name)
    writer = Writer(Ledger(target.parent / "main.beancount"), link)
    preview = writer.preview(entries(lunch()))
    writer.add(preview.text, preview.digest or "")
    assert link.is_symlink()
    assert preview.text in target.read_text()


def test_read_tools_see_the_new_entry_at_once(tmp_path: Path) -> None:
    _, writer = make(tmp_path)
    preview = writer.preview(entries(lunch(narration="Seen at once")))
    writer.add(preview.text, preview.digest or "")
    narrations = [
        e.narration
        for e in writer._ledger.get().entries
        if isinstance(e, data.Transaction)
    ]
    assert "Seen at once" in narrations


def test_no_hidden_file_is_left_behind(tmp_path: Path) -> None:
    target, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))
    writer.add(preview.text, preview.digest or "")
    assert sorted(p.name for p in target.parent.iterdir()) == [
        "inbox.beancount",
        "main.beancount",
    ]


# -- disk errors ---------------------------------------------------------------


def broken(*_: Any, **__: Any) -> None:
    raise OSError(5, "Input/output error", "/secret/path")


@pytest.mark.parametrize("step", ["os.replace", "tempfile.mkstemp", "fcntl.flock"])
def test_a_disk_error_before_the_write_adds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    target, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))
    module, name = step.split(".")
    monkeypatch.setattr(getattr(write_module, module), name, broken)
    with pytest.raises(WriteRefused, match="nothing was added") as refused:
        writer.add(preview.text, preview.digest or "")
    assert "Input/output error" in str(refused.value)
    assert "/secret" not in str(refused.value)
    assert target.read_text() == INBOX
    assert len(list(target.parent.iterdir())) == 2


def test_a_disk_error_after_the_write_undoes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))
    monkeypatch.setattr(write_module, "sync_folder", broken)
    with pytest.raises(WriteRefused, match="The add was undone: the disk reported"):
        writer.add(preview.text, preview.digest or "")
    assert target.read_text() == INBOX


def test_a_failed_put_back_says_that_the_text_is_in_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, writer = make(tmp_path)
    preview = writer.preview(entries(lunch()))

    def sync_then_break(_: Path) -> None:
        monkeypatch.setattr(write_module.os, "replace", broken)
        broken()

    monkeypatch.setattr(write_module, "sync_folder", sync_then_break)
    with pytest.raises(WriteRefused, match="could not be put back") as refused:
        writer.add(preview.text, preview.digest or "")
    assert "The text was appended" in str(refused.value)
    assert preview.text in target.read_text()
