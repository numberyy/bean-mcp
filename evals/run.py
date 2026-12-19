# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the eval tasks through a headless AI client with only bean-mcp.

    uv run python evals/run.py --client claude --ledger /abs/path/main.beancount
    uv run python evals/run.py --client codex --ledger /abs/path/main.beancount

Claude Code gets no built-in tools, no claude.ai connectors and no user
settings: only the bean-mcp tools. Codex CLI cannot turn off its shell, so it
runs in an empty folder with a read-only sandbox and no user config, and the
report lists its shell commands. Each answer must contain the exact
expected strings. The report lists pass or fail, tool calls and usage.
This spends the account's usage, so it is not part of CI.

A task with "write" runs on its own copy of the ledger folder with the write
tools on. With "add", the agent must call the add tool with a text that holds
those strings; without it, no add call may come. No person is there to approve, so
each client must deny the add: the ledger files may never change.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAPSHOTS = HERE.parent / "tests" / "snapshots"
TOOLS, WRITE_TOOLS = (
    [tool["name"] for tool in json.loads((SNAPSHOTS / name).read_text())]
    for name in ("tools_list.json", "tools_list_write.json")
)
ADD = "beancount_add_entries"
WRITE_FILE = "invented.beancount"
# Each task is its own process on its own files.
JOBS = 4


def _plain(answer: str) -> str:
    """The answer without thousands separators, so 2,283.62 matches 2283.62."""
    return re.sub(r"(?<=\d),(?=\d{3})", "", answer)


def _server(ledger: Path, write: bool) -> dict:
    return {
        "command": sys.executable,
        "args": ["-m", "bean_mcp"]
        + (["--write", "--write-file", WRITE_FILE] if write else []),
        "env": {"BEANCOUNT_FILE": str(ledger.resolve())},
    }


def run_claude(
    prompt: str, workdir: Path, ledger: Path, write: bool, args: argparse.Namespace
) -> dict:
    mcp = workdir / "mcp.json"
    settings = workdir / "settings.json"
    server = {"type": "stdio", **_server(ledger, write)}
    mcp.write_text(json.dumps({"mcpServers": {"bean": server}}))
    expected = {f"mcp__bean__{t}" for t in TOOLS + (WRITE_TOOLS if write else [])}
    settings.write_text(json.dumps({"disableClaudeAiConnectors": True}))
    command = [
        "claude", "-p", prompt,
        "--strict-mcp-config", "--mcp-config", str(mcp),
        "--settings", str(settings), "--setting-sources", "",
        "--tools", "",
        "--allowedTools", ",".join(sorted(expected)),
        "--permission-prompts", "none", "--no-session-persistence",
        "--max-budget-usd", str(args.budget), "--model", args.model or "sonnet",
        "--output-format", "stream-json", "--verbose",
    ]  # fmt: skip
    events = _events(command, workdir)
    init = next(e for e in events if e.get("subtype") == "init")
    if set(init.get("tools", [])) != expected:
        raise SystemExit(f"Other tools loaded than expected: {init.get('tools')}")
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
        "shell_commands": [],
        "tokens": usage.get("input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("output_tokens", 0),
        "cost_usd": result.get("total_cost_usd"),
    }


def run_codex(
    prompt: str, workdir: Path, ledger: Path, write: bool, args: argparse.Namespace
) -> dict:
    server = _server(ledger, write)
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
        "shell_commands": [
            i.get("command") for i in items if i.get("type") == "command_execution"
        ],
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


def _contents(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}


def run_task(task: dict, args: argparse.Namespace) -> dict:
    write = task.get("write", False)
    with tempfile.TemporaryDirectory() as tmp:
        workdir, ledger = Path(tmp) / "work", args.ledger
        workdir.mkdir()
        if write:
            folder = shutil.copytree(args.ledger.parent, Path(tmp) / "ledger")
            ledger = folder / args.ledger.name
        before = _contents(ledger.parent)
        run = CLIENTS[args.client](task["prompt"], workdir, ledger, write, args)
        after = _contents(ledger.parent)
    problems = [
        f"the answer has no {text!r}"
        for text in task["expect"]
        if text not in _plain(run["answer"])
    ]
    added = [a.get("text", "") for name, a in run["tool_calls"] if name == ADD]
    wanted = task.get("add")
    if wanted and not any(all(w in text for w in wanted) for text in added):
        problems.append(f"no add call with {wanted}")
    if not wanted and added:
        problems.append("an add call that the task does not need")
    if after != before:
        problems.append("the ledger files changed")
    return {"id": task["id"], "passed": not problems, "problems": problems, **run}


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
    with ThreadPoolExecutor(JOBS) as pool:
        results = list(pool.map(lambda task: run_task(task, args), tasks))
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        cost = f", ${r['cost_usd']:.3f}" if r["cost_usd"] is not None else ""
        print(f"{mark} {r['id']}: {len(r['tool_calls'])} call(s), "
              f"{r['tool_errors']} error(s), {len(r['shell_commands'])} shell, "
              f"{r['tokens']} tokens{cost}")  # fmt: skip
        for name, arguments in r["tool_calls"]:
            print(f"    {name} {json.dumps(arguments)[:160]}")
        for shell in r["shell_commands"]:
            print(f"    shell: {shell}")
        if not r["passed"]:
            print(f"    problems: {'; '.join(r['problems'])}")
            print(f"    answer: {r['answer'][:400]}")
    passed = sum(r["passed"] for r in results)
    calls = sum(len(r["tool_calls"]) for r in results)
    cost = sum(r["cost_usd"] or 0 for r in results)
    print(
        f"{args.client}: {passed}/{len(results)} passed, {calls} tool calls, "
        f"${cost:.2f}"
    )
    (HERE / f"last_run_{args.client}.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
