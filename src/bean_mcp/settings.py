# SPDX-License-Identifier: GPL-2.0-or-later
"""Settings: each one has a command-line flag and an environment variable.

The README settings table lists the same names; keep the two in step.
"""

import argparse
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

N = TypeVar("N", int, float)


def _flag_env(
    parser: argparse.ArgumentParser, env: dict[str, str], name: str, default: bool
) -> bool:
    """An on/off variable; empty is the default. Other text stops the start, so
    a mistake cannot turn writing on or masking off."""
    value = env.get(name, "").strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    if value:
        parser.error(f"environment variable {name}: {env[name]!r} is not 1 or 0")
    return default


def _above_zero(kind: type[N]) -> Callable[[str], N]:
    """An argparse type, also for the text of an environment variable."""

    def parse(text: str) -> N:
        try:
            value = kind(text)
        except ValueError:
            value = kind(0)
        if not 0 < value < math.inf:
            name = "a whole number" if kind is int else "a number"
            raise argparse.ArgumentTypeError(f"{text!r} is not {name} above 0")
        return value

    return parse


@dataclass(frozen=True)
class Settings:
    ledger: str | None = None
    """BEANCOUNT_FILE: absolute path of the main ledger file."""
    bql: bool = True
    """BEAN_MCP_BQL: register the raw BQL tool."""
    mask: bool = True
    """BEAN_MCP_MASK: mask account and card numbers in ledger text."""
    write: bool = False
    """BEAN_MCP_WRITE: register the two write tools."""
    write_file: str | None = None
    """BEAN_MCP_WRITE_FILE: the included file that receives new entries."""
    query_timeout: float = 30.0
    """BEAN_MCP_QUERY_TIMEOUT: seconds before a BQL query is stopped."""
    query_memory_mb: int = 1024
    """BEAN_MCP_QUERY_MEMORY_MB: memory a BQL query may use above the server's own."""

    def ledger_path(self) -> Path:
        """The ledger path, or ValueError with a message for the model."""
        if not self.ledger:
            raise ValueError(
                "No ledger is set. Set BEANCOUNT_FILE (or --ledger) to the absolute "
                "path of your main .beancount file, then restart the server."
            )
        path = Path(self.ledger)
        if not path.is_absolute():
            raise ValueError(
                "BEANCOUNT_FILE must be an absolute path; it is a relative path. "
                "Give the full path of your main .beancount file, then restart."
            )
        return path


def parse_args(
    argv: list[str] | None = None, env: dict[str, str] | None = None
) -> tuple[Settings, bool]:
    """Settings from flags, then environment, then defaults. Also returns --check."""
    env = dict(os.environ) if env is None else env
    parser = argparse.ArgumentParser(
        prog="bean-mcp", description="MCP server for a Beancount ledger (stdio)."
    )
    parser.add_argument(
        "--ledger",
        default=env.get("BEANCOUNT_FILE"),
        help="absolute path of the main ledger file",
    )
    parser.add_argument(
        "--no-bql",
        dest="bql",
        action="store_false",
        default=_flag_env(parser, env, "BEAN_MCP_BQL", True),
        help="do not register the raw BQL tool",
    )
    parser.add_argument(
        "--no-mask",
        dest="mask",
        action="store_false",
        default=_flag_env(parser, env, "BEAN_MCP_MASK", True),
        help="do not mask account and card numbers",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        default=_flag_env(parser, env, "BEAN_MCP_WRITE", False),
        help="register the tools that preview and add entries",
    )
    parser.add_argument(
        "--write-file",
        default=env.get("BEAN_MCP_WRITE_FILE"),
        help="the included file that receives new entries, as a path from the "
        "ledger folder or an absolute path",
    )
    parser.add_argument(
        "--query-timeout",
        type=_above_zero(float),
        default=env.get("BEAN_MCP_QUERY_TIMEOUT", "30"),
        help="seconds before a BQL query is stopped",
    )
    parser.add_argument(
        "--query-memory-mb",
        type=_above_zero(int),
        default=env.get("BEAN_MCP_QUERY_MEMORY_MB", "1024"),
        help="memory in MB that a BQL query may use above the server's own",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="load the ledger, print the settings and errors, then exit",
    )
    args = parser.parse_args(argv)
    settings = Settings(
        ledger=args.ledger or None,
        bql=args.bql,
        mask=args.mask,
        write=args.write,
        write_file=args.write_file or None,
        query_timeout=args.query_timeout,
        query_memory_mb=args.query_memory_mb,
    )
    return settings, args.check
