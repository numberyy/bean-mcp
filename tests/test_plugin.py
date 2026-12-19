# SPDX-License-Identifier: GPL-2.0-or-later
"""The Claude Code plugin starts the same server version that it ships with.

`claude plugin validate` checks the manifests in CI; these tests check what
it cannot: the version pin and the tool names that the skill gives.
"""

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent
PLUGIN = ROOT / "plugin"


def test_plugin_pins_the_package_version() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    server = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["beancount"]
    assert manifest["version"] == version
    assert server["command"] == "uvx"
    assert server["args"] == [f"bean-mcp=={version}"]
    recipes = (ROOT / "docs" / "remote.md").read_text()
    assert set(re.findall(r"bean-mcp@(\S+)", recipes)) == {version}
    assert server["env"] == {
        "BEANCOUNT_FILE": "${user_config.ledger}",
        "BEAN_MCP_WRITE": "${user_config.write}",
        "BEAN_MCP_WRITE_FILE": "${user_config.write_file}",
    }


def test_the_plugin_is_read_only_until_the_user_turns_writing_on() -> None:
    """`claude plugin validate` does not check the type of a default."""
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    write = manifest["userConfig"]["write"]
    assert write["type"] == "boolean" and write["default"] is False


def test_the_skill_names_only_real_tools() -> None:
    snapshots = ROOT / "tests" / "snapshots"
    tools = {
        tool["name"]
        for name in ("tools_list.json", "tools_list_write.json")
        for tool in json.loads((snapshots / name).read_text())
    }
    skill = (PLUGIN / "skills" / "beancount" / "SKILL.md").read_text()
    named = set(re.findall(r"beancount_[a-z_]+", skill))
    assert named and named <= tools, named - tools
