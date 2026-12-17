# SPDX-License-Identifier: GPL-2.0-or-later
"""The worker limit: a timing property that the stdio path cannot check reliably."""

import threading
import time
from pathlib import Path

import pytest

from bean_mcp import bql
from bean_mcp.ledger import load_snapshot


def test_at_most_max_workers_run_at_once(
    small_ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot, _ = load_snapshot(small_ledger, masked=True)
    running, peak, lock = 0, 0, threading.Lock()
    child = bql._run_child

    def counted(*args):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        try:
            time.sleep(0.3)
            return child(*args)
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(bql, "_run_child", counted)
    threads = [
        threading.Thread(
            target=bql.run,
            args=(snapshot, "SELECT 1"),
            kwargs={"offset": 0, "limit": 1, "timeout": 30, "memory_mb": 1024},
        )
        for _ in range(bql.MAX_WORKERS + 2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak == bql.MAX_WORKERS


def test_waiting_for_a_worker_spends_the_time_limit(small_ledger: Path) -> None:
    snapshot, _ = load_snapshot(small_ledger, masked=True)
    for _ in range(bql.MAX_WORKERS):
        bql._workers.acquire()
    try:
        with pytest.raises(bql.QueryError, match="other queries were still running"):
            bql.run(snapshot, "SELECT 1", offset=0, limit=1, timeout=0.2, memory_mb=64)
    finally:
        for _ in range(bql.MAX_WORKERS):
            bql._workers.release()
