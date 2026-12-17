# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path

from fixtures import build


def test_small_fixture_passes_bean_check_and_is_stable(
    small_ledger: Path, tmp_path: Path
) -> None:
    build.check(small_ledger)
    again = build.build("small", tmp_path)
    assert small_ledger.read_bytes() == again.read_bytes()
