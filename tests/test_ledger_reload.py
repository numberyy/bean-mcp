# SPDX-License-Identifier: GPL-2.0-or-later
"""Ledger states that a test over stdio cannot reach or see."""

import gc
from pathlib import Path

import pytest

from bean_mcp import ledger as ledger_module
from bean_mcp.ledger import Ledger, LedgerUnavailable

MAIN = """option "operating_currency" "EUR"
2024-01-01 open Assets:Cash EUR
"""


def test_a_save_after_the_stability_check_reloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "main.beancount"
    main.write_text(MAIN)
    check = ledger_module._changed_since
    saved = False

    def save_then_check(paths, started_ns):
        nonlocal saved
        if not saved:
            saved = True
            with main.open("a") as f:
                f.write("2024-01-02 open Assets:Other EUR\n")
        return check(paths, 0) and False  # the save is not seen by this check

    monkeypatch.setattr(ledger_module, "_changed_since", save_then_check)
    ledger = Ledger(main)
    assert len(ledger.get().entries) == 1
    assert len(ledger.get().entries) == 2


def test_garbage_collection_is_on_again_after_a_load(tmp_path: Path) -> None:
    main = tmp_path / "ledger" / "main.beancount"
    main.parent.mkdir()
    main.write_text(MAIN)
    ledger = Ledger(main)
    ledger.get()
    assert gc.isenabled()
    (tmp_path / "outside.beancount").write_text("2024-01-02 open Assets:B\n")
    main.write_text(MAIN + 'include "../outside.beancount"\n')
    with pytest.raises(LedgerUnavailable):
        ledger.reload()
    assert gc.isenabled()
