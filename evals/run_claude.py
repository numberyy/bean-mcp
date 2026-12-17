# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the eval tasks through headless Claude Code with only bean-mcp.

    uv run python evals/run_claude.py --ledger /abs/path/main.beancount

Claude Code gets no built-in tools, no claude.ai connectors and no user
settings: only the bean-mcp tools. Each answer must contain the exact
expected strings. The report lists pass or fail, tool calls and cost.
This spends the account's usage, so it is not part of CI.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = ["beancount_describe_ledger", "beancount_query"]


def _plain(answer: str) -> str:
    """The answer without thousands separators, so 2,283.62 matches 2283.62."""
    return re.sub(r"(?<=\d),(?=\d{3})", "", answer)


def run_task(task: dict, workdir: Path, mcp: Path, settings: Path, args) -> dict:
    command = [
        "claude", "-p", task["prompt"],
        "--strict-mcp-config", "--mcp-config", str(mcp),
        "--settings", str(settings), "--setting-sources", "",
        "--tools", "",
        "--allowedTools", ",".join(f"mcp__bean__{t}" for t in TOOLS),
        "--permission-prompts", "none", "--no-session-persistence",
        "--max-budget-usd", str(args.budget), "--model", args.model,
        "--output-format", "stream-json", "--verbose",
    ]  # fmt: skip
    proc = subprocess.run(
        command, cwd=workdir, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    init = next(e for e in events if e.get("subtype") == "init")
    allowed = {f"mcp__bean__{t}" for t in TOOLS}
    if set(init.get("tools", [])) - allowed:
        raise SystemExit(f"Unexpected tools loaded: {init['tools']}")
    calls = [
        block
        for e in events
        if e.get("type") == "assistant"
        for block in e["message"]["content"]
        if block.get("type") == "tool_use"
    ]
    errors = [
        block
        for e in events
        if e.get("type") == "user"
        for block in e["message"]["content"]
        if isinstance(block, dict) and block.get("is_error")
    ]
    result = next(e for e in events if e.get("type") == "result")
    answer = result.get("result") or ""
    return {
        "id": task["id"],
        "passed": all(x in _plain(answer) for x in task["expect"]),
        "tool_calls": [
            (c["name"].removeprefix("mcp__bean__"), c["input"]) for c in calls
        ],
        "tool_errors": len(errors),
        "turns": result.get("num_turns"),
        "cost_usd": result.get("total_cost_usd"),
        "answer": answer,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--budget", type=float, default=0.25, help="USD per task")
    parser.add_argument("--only", nargs="*", help="task ids")
    args = parser.parse_args()
    tasks = json.loads((HERE / "tasks.json").read_text())
    tasks = [t for t in tasks if not args.only or t["id"] in args.only]
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        mcp = workdir / "mcp.json"
        settings = workdir / "settings.json"
        server = {
            "type": "stdio",
            "command": sys.executable,
            "args": ["-m", "bean_mcp"],
            "env": {"BEANCOUNT_FILE": str(args.ledger.resolve())},
        }
        mcp.write_text(json.dumps({"mcpServers": {"bean": server}}))
        settings.write_text(json.dumps({"disableClaudeAiConnectors": True}))
        results = [run_task(t, workdir, mcp, settings, args) for t in tasks]
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"{mark} {r['id']}: {len(r['tool_calls'])} call(s), "
              f"{r['tool_errors']} error(s), ${r['cost_usd']:.3f}")  # fmt: skip
        for name, arguments in r["tool_calls"]:
            print(f"    {name} {json.dumps(arguments)[:160]}")
        if not r["passed"]:
            print(f"    answer: {r['answer'][:400]}")
    passed = sum(r["passed"] for r in results)
    cost = sum(r["cost_usd"] or 0 for r in results)
    print(f"{passed}/{len(results)} passed, ${cost:.3f} total")
    (HERE / "last_run.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
