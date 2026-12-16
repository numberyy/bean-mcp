# SPDX-License-Identifier: GPL-2.0-or-later
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fixtures import build
from harness import serve
from mcp import Client


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def small_ledger(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build.build("small", tmp_path_factory.mktemp("fixture"))


@pytest.fixture(scope="session")
async def client(small_ledger: Path) -> AsyncIterator[Client]:
    """One server on the small fixture for all read-only tests."""
    async with serve({"BEANCOUNT_FILE": str(small_ledger)}) as client:
        yield client
