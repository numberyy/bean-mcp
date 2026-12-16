# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path

from fixtures import build


def test_small_fixture_passes_bean_check_and_is_stable(tmp_path: Path) -> None:
    first = build.build("small", tmp_path / "a")
    build.check(first)
    second = build.build("small", tmp_path / "b")
    assert first.read_bytes() == second.read_bytes()
