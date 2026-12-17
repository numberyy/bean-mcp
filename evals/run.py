# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the eval tasks through a headless AI client with only bean-mcp.

    uv run python evals/run.py --client claude --ledger /abs/path/main.beancount
    uv run python evals/run.py --client codex --ledger /abs/path/main.beancount

Claude Code gets no built-in tools, no claude.ai connectors and no user
settings: only the bean-mcp tools. Codex CLI cannot turn off its shell, so it
runs in an empty folder with a read-only sandbox and no user config, and the
report counts its shell commands. Each answer must contain the exact
expected strings. The report lists pass or fail, tool calls and usage.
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
SNAPSHOT = HERE.parent / "tests" / "snapshots" / "tools_list.json"
TOOLS = [tool["name"] for tool in json.loads(SNAPSHOT.read_text())]


def _plain(answer: str) -> str:
    """The answer without thousands separators, so 2,283.62 matches 2283.62."""
    return re.sub(r"(?<=\d),(?=\d{3})", "", answer)


def _server(ledger: Path) -> dict:
    return {
        "command": sys.executable,
        "args": ["-m", "bean_mcp"],
        "env": {"BEANCOUNT_FILE": str(ledger.resolve())},
    }


def run_claude(prompt: str, workdir: Path, args: argparse.Namespace) -> dict:
    mcp = workdir / "mcp.json"
    settings = workdir / "settings.json"
    server = {"type": "stdio", **_server(args.ledger)}
    mcp.write_text(json.dumps({"mcpServers": {"bean": server}}))
    settings.write_text(json.dumps({"disableClaudeAiConnectors": True}))
    command = [
        "claude", "-p", prompt,
        "--strict-mcp-config", "--mcp-config", str(mcp),
        "--settings", str(settings), "--setting-sources", "",
        "--tools", "",
        "--allowedTools", ",".join(f"mcp__bean__{t}" for t in TOOLS),
        "--permission-prompts", "none", "--no-session-persistence",
        "--max-budget-usd", str(args.budget), "--model", args.model or "sonnet",
        "--output-format", "stream-json", "--verbose",
    ]  # fmt: skip
    events = _events(command, workdir)
    init = next(e for e in events if e.get("subtype") == "init")
    allowed = {f"mcp__bean__{t}" for t in TOOLS}
    if set(init.get("tools", [])) - allowed:
        raise SystemExit(f"Unexpected tools loaded: {init['tools']}")
    blocks = [
        (e["type"], block)
        for e in events
        if e.get("type") in ("assistant", "user")
        for block in e["message"]["content"]
        if isinstance(block, dict)
    ]
    result = next(e for e in events if e.get("type") == "result")
    usage = result.get("usage") or {}
    return {
        "answer": result.get("result") or "",
        "tool_calls": [
            (b["name"].removeprefix("mcp__bean__"), b["input"])
            for kind, b in blocks
            if kind == "assistant" and b.get("type") == "tool_use"
        ],
        "tool_errors": sum(
            1 for kind, b in blocks if kind == "user" and b.get("is_error")
        ),
        "shell_commands": 0,
        "tokens": usage.get("input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("output_tokens", 0),
        "cost_usd": result.get("total_cost_usd"),
    }


def run_codex(prompt: str, workdir: Path, args: argparse.Namespace) -> dict:
    server = _server(args.ledger)
    env = ", ".join(f"{k} = {json.dumps(v)}" for k, v in server["env"].items())
    command = [
        "codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
        "--ignore-user-config", "--ignore-rules", "--sandbox", "read-only",
        "-C", str(workdir),
        "-c", 'approval_policy="never"',
        "-c", f"mcp_servers.bean.command={json.dumps(server['command'])}",
        "-c", f"mcp_servers.bean.args={json.dumps(server['args'])}",
        "-c", f"mcp_servers.bean.env={{{env}}}",
        *(["--model", args.model] if args.model else []),
        prompt,
    ]  # fmt: skip
    events = _events(command, workdir)
    items = [e["item"] for e in events if e.get("type") == "item.completed"]
    messages = [i["text"] for i in items if i.get("type") == "agent_message"]
    calls = [i for i in items if i.get("type") == "mcp_tool_call"]
    usage = next((e["usage"] for e in events if e.get("type") == "turn.completed"), {})
    return {
        "answer": messages[-1] if messages else "",
        "tool_calls": [(c.get("tool"), c.get("arguments")) for c in calls],
        "tool_errors": sum(1 for c in calls if c.get("error")),
        "shell_commands": sum(1 for i in items if i.get("type") == "command_execution"),
        "tokens": usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
        "cost_usd": None,
    }


def _events(command: list[str], workdir: Path) -> list[dict]:
    proc = subprocess.run(
        command, cwd=workdir, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    events = []
    for line in proc.stdout.splitlines():
        if line.startswith("{"):
            events.append(json.loads(line))
    if not events:
        raise SystemExit(f"{command[0]} gave no events: {proc.stderr[-2000:]}")
    return events


CLIENTS = {"claude": run_claude, "codex": run_codex}


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--client", choices=sorted(CLIENTS), required=True)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--model", help="default: sonnet for claude; codex's own")
    parser.add_argument("--budget", type=float, default=0.25, help="USD per task")
    parser.add_argument("--only", nargs="*", help="task ids")
    args = parser.parse_args()
    tasks = json.loads((HERE / "tasks.json").read_text())
    tasks = [t for t in tasks if not args.only or t["id"] in args.only]
    results = []
    for task in tasks:
        with tempfile.TemporaryDirectory() as tmp:
            run = CLIENTS[args.client](task["prompt"], Path(tmp), args)
        passed = all(x in _plain(run["answer"]) for x in task["expect"])
        results.append({"id": task["id"], "passed": passed, **run})
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        cost = f", ${r['cost_usd']:.3f}" if r["cost_usd"] is not None else ""
        print(f"{mark} {r['id']}: {len(r['tool_calls'])} call(s), "
              f"{r['tool_errors']} error(s), {r['shell_commands']} shell, "
              f"{r['tokens']} tokens{cost}")  # fmt: skip
        for name, arguments in r["tool_calls"]:
            print(f"    {name} {json.dumps(arguments)[:160]}")
        if not r["passed"]:
            print(f"    answer: {r['answer'][:400]}")
    passed = sum(r["passed"] for r in results)
    calls = sum(len(r["tool_calls"]) for r in results)
    print(f"{args.client}: {passed}/{len(results)} passed, {calls} tool calls")
    (HERE / f"last_run_{args.client}.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
