# SPDX-License-Identifier: GPL-2.0-or-later
"""A save in the gap after the stability check: timing the stdio path cannot hit."""

from pathlib import Path

import pytest

from bean_mcp import ledger as ledger_module
from bean_mcp.ledger import Ledger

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
