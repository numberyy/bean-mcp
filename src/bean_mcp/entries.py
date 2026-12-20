# SPDX-License-Identifier: GPL-2.0-or-later
"""New ledger entries: the input model, the build, the render and the round trip.

The text of new entries is always what Beancount's printer writes. The round
trip is the allow-list: the text must parse back alone, with no error and no
option, into the same entries of the five allowed types, and print again to the
same text. So the text cannot hold an option, a plugin, an include or any
other line that was not built from the input.
"""

import datetime
from collections.abc import Sequence
from decimal import Decimal
from typing import Annotated, Any, Literal

from beancount.core import data, position
from beancount.core.amount import Amount as BeancountAmount
from beancount.core.number import MISSING as _MISSING
from beancount.parser import parser, printer
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    TypeAdapter,
    field_validator,
)

from bean_mcp.serialize import type_name

MAX_ENTRIES = 20

Number = Annotated[
    str,
    Field(pattern=r"^-?\d+(\.\d+)?$", description="A decimal number as text: -12.50."),
]
Currency = Annotated[str, Field(description="A commodity code, such as USD.")]
Account = Annotated[str, Field(description="A full account name: Assets:Bank:Cash.")]
# Beancount's lexer rule for a metadata key.
MetaKey = Annotated[str, Field(pattern=r"^[a-z][a-zA-Z0-9_-]+$")]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Amount(_Input):
    number: Number
    currency: Currency


class DateValue(_Input):
    date: datetime.date


class NumberValue(_Input):
    number: Number


# JSON has no date or decimal type, so those two values have their own shape.
MetaValue = StrictStr | StrictBool | DateValue | NumberValue


class _Entry(_Input):
    date: datetime.date
    meta: dict[MetaKey, MetaValue] = Field(
        default_factory=dict,
        description='Metadata: text, true/false, {"date": "2024-01-31"} '
        'or {"number": "12.50"}.',
    )

    @field_validator("meta")
    @classmethod
    def _not_reserved(cls, meta: dict[str, Any]) -> dict[str, Any]:
        for key in ("filename", "lineno"):
            if key in meta:
                raise ValueError(f"the metadata key {key!r} is set by Beancount")
        return meta


class Cost(_Input):
    """The cost of a lot. With no field, the posting reduces the matching lot."""

    number: Number | None = Field(default=None, description="Cost per unit.")
    currency: Currency | None = None
    date: datetime.date | None = None
    label: str | None = None


class Posting(_Input):
    account: Account
    units: Amount | None = Field(
        default=None,
        description="Leave out on one posting; Beancount fills it in.",
    )
    cost: Cost | None = None
    price: Amount | None = Field(default=None, description="Price per unit.")


class Transaction(_Entry):
    type: Literal["transaction"]
    flag: Literal["*", "!"] = "*"
    payee: str | None = None
    narration: str = ""
    tags: list[str] = Field(default_factory=list, description="Tags without #.")
    links: list[str] = Field(default_factory=list, description="Links without ^.")
    postings: list[Posting] = Field(min_length=1)


class Balance(_Entry):
    type: Literal["balance"]
    account: Account
    amount: Amount


class Note(_Entry):
    type: Literal["note"]
    account: Account
    comment: str


class Price(_Entry):
    type: Literal["price"]
    currency: Currency = Field(description="The commodity that is priced.")
    amount: Amount


class Open(_Entry):
    type: Literal["open"]
    account: Account
    currencies: list[Currency] = Field(default_factory=list)
    booking: Literal["STRICT", "NONE", "AVERAGE", "FIFO", "LIFO", "HIFO"] | None = None


Entry = Annotated[
    Transaction | Balance | Note | Price | Open, Field(discriminator="type")
]
Entries = Annotated[list[Entry], Field(min_length=1, max_length=MAX_ENTRIES)]
ENTRIES = TypeAdapter(Entries)
# The parser puts MISSING where a number, currency or units are left out; the
# type stubs of Beancount do not allow it there.
MISSING: Any = _MISSING
_TYPES = (data.Transaction, data.Balance, data.Note, data.Price, data.Open)


class WriteRefused(Exception):
    """The entries or the write are refused. The message is safe to show."""


def _number(text: str | None) -> Any:
    return MISSING if text is None else Decimal(text)


def _amount(value: Amount) -> BeancountAmount:
    return BeancountAmount(Decimal(value.number), value.currency)


def _meta(entry: _Entry) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for key, value in entry.meta.items():
        if isinstance(value, DateValue):
            meta[key] = value.date
        elif isinstance(value, NumberValue):
            meta[key] = Decimal(value.number)
        else:
            meta[key] = value
    return meta


def _posting(posting: Posting) -> data.Posting:
    cost = None
    if posting.cost is not None:
        c = posting.cost
        cost = position.CostSpec(
            _number(c.number), None, c.currency or MISSING, c.date, c.label, False
        )
    return data.Posting(
        posting.account,
        _amount(posting.units) if posting.units else MISSING,
        cost,
        _amount(posting.price) if posting.price else None,
        None,
        None,
    )


def build(entry: Entry) -> data.Directive:
    """Make the Beancount entry, as the parser would make it from the text."""
    meta = _meta(entry)
    if isinstance(entry, Transaction):
        return data.Transaction(
            meta,
            entry.date,
            entry.flag,
            entry.payee,
            entry.narration,
            frozenset(entry.tags),
            frozenset(entry.links),
            [_posting(p) for p in entry.postings],
        )
    if isinstance(entry, Balance):
        return data.Balance(
            meta, entry.date, entry.account, _amount(entry.amount), None, None
        )
    if isinstance(entry, Note):
        if '"' in entry.comment or "\\" in entry.comment:
            raise WriteRefused(
                "A note comment cannot hold a double quote or a backslash: "
                "Beancount's printer writes them without escapes."
            )
        return data.Note(
            meta, entry.date, entry.account, entry.comment, frozenset(), frozenset()
        )
    if isinstance(entry, Price):
        return data.Price(meta, entry.date, entry.currency, _amount(entry.amount))
    return data.Open(
        meta,
        entry.date,
        entry.account,
        entry.currencies or None,  # pyright: ignore[reportArgumentType] -- the parser gives None for no currencies
        data.Booking[entry.booking] if entry.booking else None,
    )


def without_position(entry: data.Directive) -> data.Directive:
    """The entry without its file and line, to compare built and parsed entries."""
    meta = {k: v for k, v in entry.meta.items() if k not in ("filename", "lineno")}
    entry = entry._replace(meta=meta)
    if isinstance(entry, data.Transaction):
        entry = entry._replace(postings=[p._replace(meta=None) for p in entry.postings])
    return entry


def render(entries: Sequence[Entry]) -> tuple[str, list[data.Directive]]:
    """Build, sort and print the entries; check the text with the round trip.
    Return the text and the entries parsed from it.

    The whole batch is refused if one entry is refused.
    """
    if not 1 <= len(entries) <= MAX_ENTRIES:
        raise WriteRefused(f"Give 1 to {MAX_ENTRIES} entries, not {len(entries)}.")
    built = []
    for number, entry in enumerate(entries, start=1):
        try:
            built.append(build(entry))
        except WriteRefused as exc:
            raise WriteRefused(f"Entry {number}: {exc}") from None
    # The parser sorts by date, then type, then line: print in that order.
    built.sort(key=lambda e: (e.date, data.SORT_ORDER.get(type(e), 0)))
    text = "\n".join(printer.format_entry(e) for e in built)
    parsed = parse(text)
    if len(parsed) != len(built):
        raise WriteRefused("The text reads back as a different number of entries.")
    for entry, again in zip(built, parsed, strict=True):
        if without_position(entry) != without_position(again):
            raise WriteRefused(
                f"The {type_name(entry)} of {entry.date} does not read "
                "back as the same entry; check its accounts, currencies, tags, "
                "links and texts."
            )
    return text, parsed


def _set_options(options: dict[str, Any]) -> dict[str, Any]:
    # dcontext is not set by an option: the parser computes it from the numbers.
    return {k: v for k, v in options.items() if k != "dcontext"}


def parse(text: str) -> list[data.Directive]:
    """Parse new-entry text alone; refuse it unless it passes the round trip."""
    entries, errors, options = parser.parse_string(text)
    if errors:
        messages = "; ".join(
            f"line {(e.source or {}).get('lineno')}: {e.message}" for e in errors
        )
        raise WriteRefused(f"The text does not parse as Beancount entries: {messages}")
    if _set_options(options) != _set_options(parser.parse_string("")[2]):
        raise WriteRefused("The text sets an option; new entries cannot.")
    if not all(isinstance(e, _TYPES) for e in entries):
        raise WriteRefused(
            "The text holds an entry type that cannot be added; "
            "only transaction, balance, note, price and open."
        )
    if "\n".join(printer.format_entry(e) for e in entries) != text:
        raise WriteRefused(
            "The text is not exactly as Beancount prints these entries; "
            "use the text from the preview."
        )
    return entries
