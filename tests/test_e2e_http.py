# SPDX-License-Identifier: GPL-2.0-or-later
"""HTTP mode, end to end: a real server on a free loopback port."""

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from harness import HttpServer, call, call_error, serve_http, text_of
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from bean_mcp.settings import parse_args
from bean_mcp.tokens import new_token

pytestmark = pytest.mark.anyio

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
JSON = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest.fixture(scope="module")
def http(small_ledger: Path) -> Iterator[HttpServer]:
    with serve_http(small_ledger, clients=("laptop", "phone")) as server:
        yield server


def post(server: HttpServer, headers: dict[str, str], body: Any = None, path="/mcp"):
    content = body if isinstance(body, bytes) else json.dumps(body or INITIALIZE)
    return httpx2.post(
        server.url + path, headers={**JSON, **headers}, content=content, timeout=60
    )


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_http_gives_the_same_as_stdio(
    client: Client, http: HttpServer, mode: str
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = [
        ("beancount_describe_ledger", {"include_bql": True}),
        ("beancount_get_balances", {"account": "Assets:EU"}),
        ("beancount_query", {"bql": "SELECT count(*)"}),
        ("beancount_get_entry", {"entry_id": "no-such-entry"}),
        ("beancount_search_transactions", {"payee": "ACME", "limit": 3}),
    ]
    async with http.connect(mode=mode) as remote:
        assert remote.instructions == client.instructions
        assert (await remote.list_tools()).tools == (await client.list_tools()).tools
        for tool, arguments in calls:
            here = await client.call_tool(tool, arguments)
            there = await remote.call_tool(tool, arguments)
            assert (there.is_error, text_of(there), there.structured_content) == (
                here.is_error,
                text_of(here),
                here.structured_content,
            )
        uri = "beancount://accounts"
        assert (await remote.read_resource(uri)).contents == (
            await client.read_resource(uri)
        ).contents


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic bGFwdG9wOnNlY3JldA=="},
        {"Tailscale-User-Login": "alice@example.com", "X-Forwarded-User": "laptop"},
    ],
)
async def test_no_answer_without_a_token(
    http: HttpServer, headers: dict[str, str]
) -> None:
    for body in (INITIALIZE, b"x" * 5_000_000):
        answer = post(http, headers, body)
        assert answer.status_code == 401
        assert answer.headers["www-authenticate"].startswith("Bearer ")
        assert answer.json() == {
            "error": "invalid_token",
            "error_description": "Authentication required",
        }


async def test_the_hash_from_the_token_file_is_not_a_token(http: HttpServer) -> None:
    token, line = new_token("laptop")
    assert token not in line
    digest = line.split()[1]
    assert post(http, {"Authorization": f"Bearer {digest}"}).status_code == 401


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 200),
        ({"X-Forwarded-Host": "evil.test", "X-Forwarded-Proto": "https"}, 200),
        ({"Host": "localhost:9999"}, 200),
        ({"Host": "evil.test"}, 421),
        ({"Host": "localhost.evil.test"}, 421),
        ({"Origin": "https://evil.test"}, 403),
        ({"Origin": "http://localhost:3000"}, 403),
    ],
)
async def test_host_and_origin_with_a_token(
    http: HttpServer, headers: dict[str, str], status: int
) -> None:
    assert post(http, {**http.headers(), **headers}).status_code == status


async def test_only_one_endpoint_and_only_post(http: HttpServer) -> None:
    for method in ("GET", "DELETE", "PUT", "OPTIONS"):
        answer = httpx2.request(
            method, f"{http.url}/mcp", headers={**JSON, **http.headers()}
        )
        assert answer.status_code == 405, method
    for path in ("/", "/mcp/", "/sse", "/.well-known/oauth-protected-resource"):
        assert post(http, http.headers(), path=path).status_code == 404, path
    assert post(http, http.headers(), b"x" * 5_000_000).status_code == 413


async def test_named_hosts_replace_the_loopback_names(small_ledger: Path) -> None:
    args = ["--allowed-hosts", "bean.example.test, 192.0.2.7"]
    with serve_http(small_ledger, args) as server:
        for host, status in {
            "bean.example.test": 200,
            "bean.example.test:8443": 200,
            "192.0.2.7:8321": 200,
            "localhost": 421,
        }.items():
            answer = post(server, {**server.headers(), "Host": host})
            assert answer.status_code == status, host


async def test_many_calls_at_once(http: HttpServer) -> None:
    counts: list[str] = []
    async with http.connect("laptop") as laptop, http.connect("phone") as phone:

        async def count(client: Client) -> None:
            result = await call(client, "beancount_query", bql="SELECT count(*)")
            counts.append(result["rows"][0][0])

        async with anyio.create_task_group() as tasks:
            for number in range(20):
                tasks.start_soon(count, laptop if number % 2 else phone)
    assert len(counts) == 20 and len(set(counts)) == 1
    lines = [line.split()[1] for line in http.log().splitlines()[-20:]]
    assert sorted(lines) == ["laptop"] * 10 + ["phone"] * 10


async def test_the_log_names_the_client_and_no_ledger_data(small_ledger: Path) -> None:
    account = "Assets:EU:Fictbank:Nowhere"
    with serve_http(small_ledger, clients=("laptop", "phone")) as server:
        async with server.connect("phone") as client:
            await call(client, "beancount_get_balances", account="Assets:EU")
            await call_error(client, "beancount_get_balances", account=account)
            await client.read_resource("beancount://accounts")
        forged = {"name": "x\nlaptop tools/call 'forged' ok", "arguments": {}}
        body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": forged}
        assert post(server, server.headers("laptop"), body).status_code == 200
        body = {**body, "method": "prompts/get"}
        assert "no prompts" in post(server, server.headers("laptop"), body).text
        assert post(server, {"Authorization": "Bearer wrong"}).status_code == 401
        lines = [line.split(" ", 1)[1] for line in server.log().splitlines()]
        everything = server.log()
        tokens = server.tokens.values()
    assert lines[0].startswith("bean-mcp listens on http://127.0.0.1:")
    assert lines[0].endswith("for laptop, phone")
    numbers = re.compile(r" \d+\.\d\d s \d+ characters$")
    assert all(numbers.search(line) for line in lines[1:5])
    assert [numbers.sub("", line) for line in lines[1:5]] == [
        "phone tools/call 'beancount_get_balances' ok",
        "phone tools/call 'beancount_get_balances' error",
        "phone resources/read 'beancount://accounts' ok",
        "laptop tools/call \"x\\nlaptop tools/call 'forged' ok\" error",
    ]
    assert lines[5:] == ["refused a request with an unknown token"]
    for secret in ("Assets", "Fictbank", "wrong", *tokens):
        assert secret not in everything


async def test_a_failed_call_over_stdio_leaves_no_account_name_in_the_log(
    small_ledger: Path, tmp_path: Path
) -> None:
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "bean_mcp", "--ledger", str(small_ledger)]
    )
    with (tmp_path / "log").open("w") as log:
        async with Client(stdio_client(params, errlog=log)) as client:
            await call_error(client, "beancount_get_balances", account="Assets:Nowhere")
    assert "Assets" not in (tmp_path / "log").read_text()


# It runs for years, so only a time limit or a kill ends it.
ENDLESS = f"SELECT account WHERE '{'a' * 60}b' ~ '^(a+)+$'"
ENDLESS_CALL = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {"name": "beancount_query", "arguments": {"bql": ENDLESS}},
}


def query_processes(server: HttpServer) -> list[str]:
    command = ["pgrep", "-P", str(server.process.pid)]
    return subprocess.run(command, capture_output=True, text=True).stdout.split()


def runs(pid: str) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True)
    return state.stdout.strip()[:1] not in (b"", b"Z")


def port_is_free(server: HttpServer) -> bool:
    host, port = server.url.removeprefix("http://").split(":")
    with socket.socket() as probe:
        return probe.connect_ex((host, int(port))) != 0


async def until(condition: Callable[[], Any], seconds: float = 15) -> Any:
    with anyio.fail_after(seconds):
        while not (value := condition()):
            await anyio.sleep(0.05)
        return value


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT, signal.SIGKILL])
async def test_a_stop_during_a_query_leaves_nothing_behind(
    small_ledger: Path, stop: signal.Signals
) -> None:
    with serve_http(small_ledger, ["--query-timeout", "2"]) as server:
        answers: list[httpx2.Response] = []

        def ask() -> None:
            with contextlib.suppress(httpx2.TransportError):
                answers.append(post(server, server.headers(), ENDLESS_CALL))

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(anyio.to_thread.run_sync, ask)
            [query] = await until(lambda: query_processes(server))
            server.process.send_signal(stop)
            await until(lambda: server.process.poll() is not None)
            await until(lambda: not runs(query))
        assert port_is_free(server)
        assert "Traceback" not in server.log()
        if stop is signal.SIGKILL:
            assert not answers
        else:
            assert "ran longer than 2 s" in answers[0].text


async def test_a_stop_signal_ends_a_query_process(small_ledger: Path) -> None:
    """systemd sends it to every process of a service."""
    with serve_http(small_ledger) as server:
        async with anyio.create_task_group() as tasks:
            headers = server.headers()
            tasks.start_soon(
                anyio.to_thread.run_sync, post, server, headers, ENDLESS_CALL
            )
            [query] = await until(lambda: query_processes(server))
            os.kill(int(query), signal.SIGTERM)
            await until(lambda: not runs(query), 5)


async def test_a_client_cannot_hold_a_stream_open(http: HttpServer) -> None:
    async with http.connect() as client:
        capabilities = client.server_capabilities
        assert capabilities.tools and not capabilities.tools.list_changed
        assert capabilities.resources and not capabilities.resources.subscribe
    version = "2026-07-28"
    meta = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    method = "subscriptions/listen"
    params = {"notifications": {"toolsListChanged": True}, "_meta": meta}
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    headers = {"MCP-Protocol-Version": version, "Mcp-Method": method}
    answer = post(http, {**http.headers(), **headers}, body)
    assert answer.status_code == 404
    assert answer.json()["error"]["message"] == "Method not found"


async def test_a_half_sent_request_does_not_block_a_stop(small_ledger: Path) -> None:
    with serve_http(small_ledger, ["--query-timeout", "1"]) as server:
        host, port = server.url.removeprefix("http://").split(":")
        head = {**JSON, **server.headers(), "Host": host, "Content-Length": "500"}
        lines = ["POST /mcp HTTP/1.1", *(f"{k}: {v}" for k, v in head.items()), "", "{"]
        with socket.create_connection((host, int(port))) as client:
            client.sendall("\r\n".join(lines).encode())
            await anyio.sleep(0.5)
            server.process.terminate()
            await until(lambda: server.process.poll() is not None, 10)


async def test_health_answers_while_the_ledger_loads(tmp_path: Path) -> None:
    (tmp_path / "invented_wait.py").write_text(
        "import pathlib, time\n"
        "__plugins__ = ('wait',)\n"
        "def wait(entries, options):\n"
        "    while not pathlib.Path(__file__).with_name('go').exists():\n"
        "        time.sleep(0.01)\n"
        "    return entries, []\n"
    )
    ledger = tmp_path / "main.beancount"
    ledger.write_text(
        'option "insert_pythonpath" "TRUE"\nplugin "invented_wait"\n'
        "2024-01-01 open Assets:Cash EUR\n"
    )
    with serve_http(ledger) as server:
        for headers in ({}, {"Host": "anything.example.test"}):
            answer = httpx2.get(f"{server.url}/health", headers=headers)
            assert (answer.status_code, answer.text) == (200, "ok")
        (tmp_path / "go").touch()
        async with server.connect() as client:
            described = await call(client, "beancount_describe_ledger")
            assert described["open_account_count"] == 1


def token_file(tmp_path: Path, text: str | None = None) -> str:
    path = tmp_path / "tokens"
    path.write_text(new_token("laptop")[1] if text is None else text)
    return str(path)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--http", "127.0.0.1:0"], "--http needs --token-file"),
        (
            ["--http", "127.0.0.1:0", "--token-file", "FILE", "--write-file", "new"],
            "read-only",
        ),
        (["--token-file", "FILE"], "are only for --http"),
        (["--allowed-hosts", "a.test"], "are only for --http"),
        (["--http", "8321", "--token-file", "FILE"], "is not HOST:PORT"),
        (["--http", ":8321", "--token-file", "FILE"], "is not HOST:PORT"),
        (["--http", "127.0.0.1:65536", "--token-file", "FILE"], "is not HOST:PORT"),
        (["--http", "::1:8321", "--token-file", "FILE"], "is not HOST:PORT"),
        (["--http", "127.0.0.1:0", "--token-file", "/no/file"], "cannot read"),
        (["--allowed-hosts", "https://a.test"], "leave out the scheme"),
        (["--new-token", "my phone"], "is not a client name"),
    ],
)
def test_a_wrong_http_setting_stops_the_start(
    args: list[str], message: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = token_file(tmp_path)
    with pytest.raises(SystemExit) as stop:
        parse_args([file if a == "FILE" else a for a in args], {})
    assert stop.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("text", ["", "# only a comment\n", "\n"])
def test_a_token_file_with_no_clients_stops_the_start(
    text: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        parse_args(["--token-file", token_file(tmp_path, text)], {})
    assert "has no clients" in capsys.readouterr().err


def test_a_wrong_line_in_the_token_file_is_named_but_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    token, line = new_token("laptop")
    for wrong in (f"phone {token}", token, f"my phone {line.split()[1]}"):
        with pytest.raises(SystemExit):
            parse_args(["--token-file", token_file(tmp_path, f"{line}\n{wrong}\n")], {})
        error = capsys.readouterr().err
        assert "line 2 of" in error and token not in error


def test_http_settings_from_the_environment(tmp_path: Path) -> None:
    env = {
        "BEAN_MCP_HTTP": "[::1]:8321",
        "BEAN_MCP_TOKEN_FILE": token_file(tmp_path),
        "BEAN_MCP_ALLOWED_HOSTS": "Bean.Example.Test,[2001:db8::1]",
    }
    settings, _ = parse_args([], env)
    assert settings.http == ("::1", 8321) and str(settings.clients) == "laptop"
    assert settings.allowed_hosts == ["bean.example.test", "[2001:db8::1]"]
    off, _ = parse_args([], dict.fromkeys(env, ""))
    assert off.http is None and off.clients is None and off.allowed_hosts == []


def test_new_token_prints_a_token_and_the_line_for_its_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stop:
        parse_args(["--new-token", "laptop"], {})
    assert stop.value.code == 0
    token, line = (
        text.strip()
        for text in capsys.readouterr().out.splitlines()
        if text[:2] == "  "
    )
    args = ["--http", "127.0.0.1:0", "--token-file"]
    settings, _ = parse_args([*args, token_file(tmp_path, f"# mine\n{line}\n")], {})
    assert settings.clients is not None
    assert settings.clients.find(token) == "laptop"
    assert settings.clients.find(line.split()[1]) is None
