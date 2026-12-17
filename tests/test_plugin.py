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
    assert server["env"] == {"BEANCOUNT_FILE": "${user_config.ledger}"}


def test_the_skill_names_only_real_tools() -> None:
    snapshot = json.loads(
        (ROOT / "tests" / "snapshots" / "tools_list.json").read_text()
    )
    tools = {tool["name"] for tool in snapshot}
    skill = (PLUGIN / "skills" / "beancount" / "SKILL.md").read_text()
    named = set(re.findall(r"beancount_[a-z_]+", skill))
    assert named and named <= tools, named - tools
