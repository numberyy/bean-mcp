# SPDX-License-Identifier: GPL-2.0-or-later
"""The BQL fence and the query worker.

The fence parses the text first and allows one SELECT, JOURNAL or BALANCES
statement. beanquery runs only the first statement of a text and drops the
rest without an error, so any text after it is refused. Each query gets a new
connection, so a table that an earlier query made cannot leak into it.

A query has no cost limit in beanquery (a `balance` column took 43 s and
5.6 GB at 115k entries, and LIMIT does not bound it). So each query runs in a
child process forked from the server, which already holds the loaded ledger.
The child has a memory limit; the parent kills it at the time limit, and a timer
ends it a second later if the server itself was killed. At most
MAX_WORKERS children run at once, so parallel calls cannot multiply the
memory limit; a call that waits for a free worker spends its own time limit.
The child runs with no garbage collection: it ends after one query, and a
collection would copy the memory pages of the whole ledger from the server.

A child forked while another thread imports a module would wait for that import
lock until the time limit if it needs the same module. So the server loads the
modules of a query at its start, and it never forks during a parse: each parse
tries to import colorama again, and the child parses too.
"""

import gc
import multiprocessing
import os
import resource
import signal
import threading
import time
from dataclasses import dataclass
from multiprocessing.connection import Connection
from typing import Any

import beanquery
import beanquery.sources.beancount
from beanquery import parser
from beanquery.parser import ast

from bean_mcp.ledger import Snapshot
from bean_mcp.serialize import MAX_PAGE_CHARS, escape_md, fit, to_json

ALLOWED = (ast.Select, ast.Journal, ast.Balances)
MAX_BQL_CHARS = 4000
MAX_WORKERS = 2
_workers = threading.BoundedSemaphore(MAX_WORKERS)
_parse_or_fork = threading.Lock()


class QueryError(Exception):
    """A query was refused or failed. The message is safe to show to the model."""


@dataclass(frozen=True)
class QueryResult:
    columns: list[dict[str, str]]
    rows: list[list[Any]]
    total_rows: int


def fence(text: str) -> str:
    """Return the one statement to run, or raise QueryError."""
    if len(text) > MAX_BQL_CHARS:
        raise QueryError(f"bql is longer than {MAX_BQL_CHARS} characters.")
    try:
        with _parse_or_fork:
            node = parser.parse(text)
    except parser.ParseError as exc:
        position = exc.parseinfo.pos
        near = text[position : position + 20]
        raise QueryError(
            f"BQL syntax error at character {position + 1}, near {near!r}."
        ) from None
    if not isinstance(node, ALLOWED):
        kind = type(node).__name__.upper()
        raise QueryError(
            f"{kind} is not allowed. Use one SELECT, JOURNAL or BALANCES statement."
        )
    end = node.parseinfo.endpos
    if text[end:].strip() not in ("", ";"):
        raise QueryError(
            "Send one statement only; the text after the first statement was refused."
        )
    return text[:end]


def _vm_bytes() -> int | None:
    try:
        with open("/proc/self/status") as status:
            for line in status:
                if line.startswith("VmSize:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        return None
    return None


def _limit_memory(extra_mb: int) -> None:
    """Limit address space to what the child has now plus extra_mb.

    Linux only for now: other systems keep only the time limit.
    """
    base = _vm_bytes()
    if base is None:
        return
    limit = base + extra_mb * 2**20
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _page(rows: list, offset: int) -> list[list]:
    """The rows that fit in one page, so the child never sends more than that."""
    page = fit([to_json(v) for v in row] for row in rows)
    if rows and not page:
        raise QueryError(
            f"Row {offset + 1} alone is larger than {MAX_PAGE_CHARS} characters. "
            "Select fewer columns, or reduce a wide column such as balance "
            "with WHERE or GROUP BY."
        )
    return page


def _child(
    out: Connection,
    snapshot: Snapshot,
    statement: str,
    offset: int,
    limit: int,
    timeout: float,
    memory_mb: int,
) -> None:
    signal.setitimer(signal.ITIMER_REAL, timeout + 1)
    # In HTTP mode the child has a copy of the server's handler, which ends nothing.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    gc.disable()
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)  # stdout is the MCP stream; the child must never write to it
    try:
        _limit_memory(memory_mb)
        connection = beanquery.connect(
            "beancount:",
            entries=snapshot.entries,
            errors=snapshot.errors,
            options=snapshot.options,
        )
        cursor = connection.execute(statement)
        rows = cursor.fetchall()
        description = cursor.description or []
        columns = [{"name": c.name, "type": c.datatype.__name__} for c in description]
        page = _page(rows[offset : offset + limit], offset)
        out.send(("ok", QueryResult(columns, page, len(rows))))
    except QueryError as exc:
        out.send(("refused", str(exc)))
    except MemoryError:
        out.send(("memory", None))
    except Exception as exc:
        out.send(("error", escape_md(f"{type(exc).__name__}: {exc}")))


def run(
    snapshot: Snapshot,
    statement: str,
    *,
    offset: int,
    limit: int,
    timeout: float,
    memory_mb: int,
) -> QueryResult:
    """Run a fenced statement in a child process. Blocks; call it from a thread."""
    started = time.monotonic()
    if not _workers.acquire(timeout=timeout):
        raise QueryError(
            f"{MAX_WORKERS} other queries were still running after {timeout:g} s. "
            "Try again, or send fewer queries at once."
        )
    try:
        return _run_child(
            snapshot, statement, offset, limit, started, timeout, memory_mb
        )
    finally:
        _workers.release()


def _run_child(
    snapshot: Snapshot,
    statement: str,
    offset: int,
    limit: int,
    started: float,
    timeout: float,
    memory_mb: int,
) -> QueryResult:
    context = multiprocessing.get_context("fork")
    with _parse_or_fork:
        receive, send = context.Pipe(duplex=False)
        child = context.Process(
            target=_child,
            args=(send, snapshot, statement, offset, limit, timeout, memory_mb),
            daemon=True,
        )
        child.start()
        send.close()
    try:
        if not receive.poll(max(started + timeout - time.monotonic(), 0)):
            raise QueryError(
                f"The query ran longer than {timeout:g} s and was stopped. Narrow it "
                "with WHERE (dates, accounts), or avoid the balance column over long "
                "ranges."
            )
        status, payload = receive.recv()
    except EOFError:
        raise QueryError(
            "The query process stopped without a result. It may have reached "
            f"the memory limit of {memory_mb} MB."
        ) from None
    finally:
        child.kill()
        child.join()
        receive.close()
    if status == "memory":
        raise QueryError(
            f"The query needed more than {memory_mb} MB and was stopped. Narrow it "
            "with WHERE, or avoid the balance column over long ranges."
        )
    if status == "refused":
        raise QueryError(payload)
    if status == "error":
        raise QueryError(f"The query failed: {payload}")
    return payload
