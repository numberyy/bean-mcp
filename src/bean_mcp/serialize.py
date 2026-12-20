# SPDX-License-Identifier: GPL-2.0-or-later
"""The one serialiser that every tool uses.

Money is a decimal string plus a currency, never a float. Ledger text can
come from outside parties (a bank import copies what a payer wrote): the
served view masks it (see ledger.py), and escape_md() keeps it from rendering
when it goes into the markdown half of a result.
"""

import datetime
import json
import re
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Any

from beancount.core.amount import Amount
from beancount.core.inventory import Inventory
from beancount.core.position import Cost, Position

_MARKDOWN = re.compile(r"([\\`*_{}\[\]()#+!<>|~])")
# A page stops early when its items pass this size, so one result (both
# halves) stays readable and far below the clients' limits.
MAX_PAGE_CHARS = 20_000


def escape_md(text: str) -> str:
    """Escape markdown, so ledger text cannot render as a link, image or table cell."""
    return _MARKDOWN.sub(r"\\\1", " ".join(text.split()))


def money(amount: Amount) -> dict[str, str]:
    return {"number": str(amount.number), "currency": amount.currency}


def type_name(entry: Any) -> str:
    """The entry type as BQL and new entries write it, such as "transaction"."""
    return type(entry).__name__.lower()


def to_json(value: Any) -> Any:
    """A plain JSON value for one beancount or beanquery value.

    Values come from the served view, so text is already masked. Entry
    metadata is left out of whole entries.
    """
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, Amount):
        return money(value)
    if isinstance(value, Cost):
        return {
            "number": str(value.number),
            "currency": value.currency,
            "date": value.date.isoformat() if value.date else None,
            "label": value.label,
        }
    if isinstance(value, Position):
        return {
            "units": money(value.units),
            "cost": to_json(value.cost) if value.cost else None,
        }
    if isinstance(value, Inventory):
        return [to_json(position) for position in value]
    if isinstance(value, tuple) and hasattr(value, "_asdict"):  # a directive or posting
        fields = {k: v for k, v in value._asdict().items() if k != "meta"}  # pyright: ignore[reportAttributeAccessIssue] -- namedtuple checked above
        return {"type": type_name(value), **to_json(fields)}
    if isinstance(value, set | frozenset):
        return sorted(to_json(v) for v in value)
    if isinstance(value, dict):
        return {str(k): to_json(v) for k, v in value.items()}
    if isinstance(value, Iterable):
        return [to_json(v) for v in value]
    return str(value)


def fit(items: Iterable[Any]) -> list[Any]:
    """The leading JSON items that together stay within MAX_PAGE_CHARS.

    Empty when the first item alone is larger; the caller says what to change.
    """
    page, size = [], 0
    for item in items:
        size += len(json.dumps(item, ensure_ascii=False))
        if size > MAX_PAGE_CHARS:
            break
        page.append(item)
    return page


def cell(value: Any) -> str:
    """One markdown table cell for a JSON value from to_json."""
    if value is None:
        return ""
    if isinstance(value, dict) and set(value) == {"number", "currency"}:
        return f"{cell(value['number'])} {cell(value['currency'])}"
    if isinstance(value, dict) and set(value) == {"units", "cost"}:
        text = cell(value["units"])
        cost = value["cost"]
        if isinstance(cost, dict) and {"number", "currency"} <= set(cost):
            text += f" {{{cell(cost['number'])} {cell(cost['currency'])}}}"
        return text
    if isinstance(value, list):
        return ", ".join(cell(v) for v in value)
    return escape_md(str(value))


def fenced(text: str, info: str = "") -> str:
    """A code block whose fence is longer than any backtick run in the text,
    so ledger text cannot close it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{info}\n{text.rstrip(chr(10))}\n{fence}"


def table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    lines = [
        "| " + " | ".join(escape_md(h) for h in headers) + " |",
        "|" + "---|" * len(headers),
    ]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)
