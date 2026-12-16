# SPDX-License-Identifier: GPL-2.0-or-later
"""The one serialiser that every tool uses.

Money is a decimal string plus a currency, never a float. Ledger text can
come from outside parties (a bank import copies what a payer wrote), so text
is masked here and escaped when it goes into the markdown half of a result.
"""

import datetime
import os
import re
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Any

from beancount.core.amount import Amount
from beancount.core.inventory import Inventory
from beancount.core.position import Cost, Position

# An IBAN: two letters, two check digits, then 10 to 30 letters or digits,
# optionally in groups of four.
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
# A card or account number: 12 to 19 digits, optionally split by spaces or dashes.
_LONG_NUMBER = re.compile(r"\b\d(?:[ -]?\d){11,18}\b")


def _keep_last_four(match: re.Match[str]) -> str:
    digits = re.sub(r"[ -]", "", match.group())
    return f"[masked …{digits[-4:]}]"


def mask(text: str) -> str:
    """Replace IBANs and long card or account numbers, keeping the last four."""
    return _LONG_NUMBER.sub(_keep_last_four, _IBAN.sub(_keep_last_four, text))


_MARKDOWN = re.compile(r"([\\`*_{}\[\]()#+!<>|~])")


def escape_md(text: str) -> str:
    """Escape markdown, so ledger text cannot render as a link, image or table cell."""
    return _MARKDOWN.sub(r"\\\1", " ".join(text.split()))


def money(amount: Amount) -> dict[str, str]:
    return {"number": str(amount.number), "currency": amount.currency}


def to_json(value: Any, masked: bool, root: str) -> Any:
    """A plain JSON value for one beancount or beanquery value.

    Paths inside the ledger folder (root) become relative; entry metadata,
    which holds the absolute file name, is left out.
    """
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, str):
        if value.startswith(root + os.sep):
            value = value[len(root) + 1 :]
        return mask(value) if masked else value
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
            "cost": to_json(value.cost, masked, root) if value.cost else None,
        }
    if isinstance(value, Inventory):
        return [to_json(position, masked, root) for position in value]
    if isinstance(value, tuple) and hasattr(value, "_asdict"):  # a directive or posting
        fields = {k: v for k, v in value._asdict().items() if k != "meta"}  # pyright: ignore[reportAttributeAccessIssue] -- namedtuple checked above
        return {"type": type(value).__name__, **to_json(fields, masked, root)}
    if isinstance(value, set | frozenset):
        return sorted(to_json(v, masked, root) for v in value)
    if isinstance(value, dict):
        return {str(k): to_json(v, masked, root) for k, v in value.items()}
    if isinstance(value, Iterable):
        return [to_json(v, masked, root) for v in value]
    return to_json(str(value), masked, root)


def cell(value: Any) -> str:
    """One markdown table cell for a JSON value from to_json."""
    if value is None:
        return ""
    if isinstance(value, dict) and set(value) == {"number", "currency"}:
        return f"{value['number']} {value['currency']}"
    if isinstance(value, dict) and "units" in value:
        text = cell(value["units"])
        if value.get("cost"):
            text += f" {{{value['cost']['number']} {value['cost']['currency']}}}"
        return text
    if isinstance(value, list):
        return ", ".join(cell(v) for v in value)
    return escape_md(str(value))


def table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    lines = [
        "| " + " | ".join(escape_md(h) for h in headers) + " |",
        "|" + "---|" * len(headers),
    ]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)
