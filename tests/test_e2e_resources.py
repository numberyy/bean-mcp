# SPDX-License-Identifier: GPL-2.0-or-later
"""The resources and the BQL guide, end to end over stdio."""

import re
from importlib import resources

import pytest
from harness import call, serve
from mcp import Client, MCPError

pytestmark = pytest.mark.anyio

GUIDE = (resources.files("bean_mcp") / "bql_guide.md").read_text()
EXAMPLES = re.findall(r"```sql\n(.+?)\n```", GUIDE, re.DOTALL)


async def read(client: Client, uri: str) -> str:
    contents = (await client.read_resource(uri)).contents
    return getattr(contents[0], "text", "")


async def test_resources_are_listed(client: Client) -> None:
    uris = {str(r.uri) for r in (await client.list_resources()).resources}
    assert uris == {"beancount://accounts", "beancount://bql-guide"}


async def test_accounts_resource_lists_open_accounts(client: Client) -> None:
    text = await read(client, "beancount://accounts")
    assert "Assets:EU:Fictbank:Checking  EUR  opened 2024-01-01\n" in text
    assert "Assets:UK:Testbank:Current" not in text  # closed


async def test_the_guide_is_a_resource_and_in_describe(client: Client) -> None:
    assert await read(client, "beancount://bql-guide") == GUIDE
    described = await call(client, "beancount_describe_ledger", include_bql=True)
    assert described["bql_guide"] == GUIDE
    overview = await call(client, "beancount_describe_ledger")
    assert overview["bql_guide"] is None


@pytest.mark.parametrize("bql", EXAMPLES)
async def test_every_guide_example_runs(client: Client, bql: str) -> None:
    result = await call(client, "beancount_query", bql=bql)
    assert result["rows"], bql


def test_the_guide_has_examples() -> None:
    assert len(EXAMPLES) >= 8


async def test_a_resource_reports_a_missing_ledger() -> None:
    async with serve() as client:
        with pytest.raises(MCPError, match="No ledger is set"):
            await client.read_resource("beancount://accounts")
