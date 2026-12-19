# SPDX-License-Identifier: GPL-2.0-or-later
"""One immutable snapshot of the ledger, reloaded when its files change.

Loads with beancount's private loader._load, as Fava does, so no pickle cache
is read or written and a read-only mount works. A tool call that finds the
files changed waits for the reload; it never sees a half-loaded ledger.

Each load is turned into a served view: every path is relative to the ledger
folder, and free text is masked when masking is on. BQL and all tools see only
this view, so no query, error or column name can reach the original text.
"""

import datetime
import gc
import hashlib
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any

from beancount import loader
from beancount.core import compare, data
from beancount.core.amount import Amount
from beancount.core.prices import PriceMap, build_price_map
from beancount.plugins import implicit_prices

# git-sync jobs write several files; wait this long after a change is seen.
SETTLE_SECONDS = 0.3
# A load is tried this many times while the files keep changing under it.
LOAD_ATTEMPTS = 3


class LedgerUnavailable(Exception):
    """The ledger cannot be served. The message is safe to show to the model.

    watched lists the files and folders whose change can end the refusal.
    """

    def __init__(self, message: str, watched: list[str] | None = None) -> None:
        super().__init__(message)
        self.watched = watched


class _Unstable(Exception):
    """The files changed during each load attempt."""


@dataclass(frozen=True)
class ErrorRecord:
    """One load error before the view: absolute path and unmasked message.

    The write check compares these between loads; never output them.
    """

    kind: str
    filename: str | None
    lineno: int | None
    message: str


@dataclass(frozen=True)
class RawLoad:
    """One raw load: what Beancount returned, before the view.

    file_hashes maps each source file to the SHA-256 of its bytes, read after
    the load.
    """

    root: Path
    entries: list[data.Directive]
    errors: list[Any]
    options: dict[str, Any]
    sources: tuple[str, ...]
    file_hashes: dict[str, str]

    @cached_property
    def error_records(self) -> tuple[ErrorRecord, ...]:
        records = []
        for error in self.errors:
            source = error.source or {}
            records.append(
                ErrorRecord(
                    kind=type(error).__name__,
                    filename=source.get("filename"),
                    lineno=source.get("lineno"),
                    message=str(error.message),
                )
            )
        return tuple(records)


def content_hash(entry: data.Directive) -> str:
    """A short hash of what an entry says, without its metadata, file and line."""
    return compare.hash_entry(entry, exclude_meta=True)[:12]


@dataclass(frozen=True)
class Snapshot:
    """The served view of one load.

    sources, error_records and file_hashes hold absolute paths and unmasked
    text: never output them.
    """

    entries: list[data.Directive]
    errors: list[Any]
    options: dict[str, Any]
    sources: tuple[str, ...]
    revision: str
    error_records: tuple[ErrorRecord, ...] = ()
    file_hashes: dict[str, str] = field(default_factory=dict)
    reload_error: str | None = None

    @cached_property
    def price_map(self) -> PriceMap:
        return build_price_map(self.entries)

    @cached_property
    def implied_prices(self) -> list[data.Price]:
        """Prices from postings, as beancount's implicit_prices plugin makes them.

        When the ledger enables that plugin, its prices are already loaded.
        """
        field = implicit_prices.METADATA_FIELD
        loaded = [
            e for e in self.entries if isinstance(e, data.Price) and field in e.meta
        ]
        if loaded:
            return loaded
        # The plugin's own errors repeat booking errors that the load reported.
        entries, _ = implicit_prices.add_implicit_prices(self.entries, self.options)
        return [e for e in entries if isinstance(e, data.Price) and field in e.meta]

    @cached_property
    def entry_ids(self) -> list[str]:
        """Stable ids: a hash of each entry's content (not line) and an ordinal."""
        seen: Counter[str] = Counter()
        ids = []
        for entry in self.entries:
            digest = content_hash(entry)
            ids.append(f"{digest}-{seen[digest]}")
            seen[digest] += 1
        return ids

    @cached_property
    def entry_index(self) -> dict[str, int]:
        return {entry_id: i for i, entry_id in enumerate(self.entry_ids)}


# An IBAN: two letters, two check digits, then 11 to 30 letters or digits,
# optionally in groups of four. No word boundaries: imported text glues
# numbers to words ("VISA4000…", "_DE89…").
_IBAN = re.compile(
    r"[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?", re.IGNORECASE
)
# Shorter codes, such as a 12-character ISIN, are not IBANs.
_IBAN_MIN_CHARS = 15
# A card or account number: 12 to 19 digits, optionally split by spaces or dashes.
_LONG_NUMBER = re.compile(r"(?<!\d)\d(?:[ -]?\d){11,18}(?!\d)")
# Fields that hold free text. Only these, and metadata values, are masked:
# identifiers (accounts, commodities, tags, links, metadata keys) never are,
# so masking cannot merge accounts or break prices.
_FREE_TEXT = {"narration", "payee", "comment", "description", "label"}
# A plugin that crashes puts a traceback in its error, with the path of each file.
_TRACEBACK_FILE = re.compile(r'(?<=File ")/[^"]*/')
# Values that hold only numbers, dates and commodity codes: nothing to change.
_NO_TEXT = (Decimal, datetime.date, int, Amount)


def _last_four(match: re.Match[str]) -> str:
    number = re.sub(r"[ -]", "", match.group())
    if not number.isdigit() and len(number) < _IBAN_MIN_CHARS:
        return match.group()
    return f"[masked …{number[-4:]}]"


def mask(text: str) -> str:
    """Replace IBANs and long card or account numbers, keeping the last four."""
    return _LONG_NUMBER.sub(_last_four, _IBAN.sub(_last_four, text))


class View:
    """Makes the served view of loaded values: relative paths everywhere, and
    masked free text when masking is on. Masking is best effort: it finds
    numbers by pattern."""

    def __init__(self, root: Path, masked: bool) -> None:
        self.prefix = str(root) + os.sep
        self.masked = masked
        # Most texts repeat (accounts, files, payees): change each one once.
        self._texts: dict[tuple[str, bool], str] = {}

    def path(self, value: Any) -> Any:
        if not isinstance(value, str) or value.startswith("<"):
            return value
        if value.startswith(self.prefix):
            return value[len(self.prefix) :]
        return Path(value).name

    def text(self, value: str, free: bool) -> str:
        served = self._texts.get((value, free))
        if served is None:
            served = value.replace(self.prefix, "")
            if free and self.masked:
                served = mask(served)
            self._texts[(value, free)] = served
        return served

    def field(self, name: str, value: Any, free: bool) -> Any:
        if name == "filename":
            return self.path(value)
        if name == "meta":
            return self.meta(value)
        if name == "message" and isinstance(value, str):
            return self.message(value)
        return self(value, free or name in _FREE_TEXT)

    def message(self, value: str) -> str:
        return _TRACEBACK_FILE.sub("", self.text(value, free=True))

    def meta(self, value: Any) -> Any:
        if not isinstance(value, dict):
            return self(value)
        return {k: self.field(k, self._number(v), free=True) for k, v in value.items()}

    def _number(self, value: Any) -> Any:
        """A whole number in metadata can be an account number without quotes."""
        if isinstance(value, Decimal) and value == value.to_integral_value():
            text = format(value, "f")
            if self.masked and mask(text) != text:
                return text
        return value

    def __call__(self, value: Any, free: bool = False) -> Any:
        if isinstance(value, str):
            return self.text(value, free)
        if value is None or isinstance(value, _NO_TEXT):
            return value
        if isinstance(value, tuple) and hasattr(value, "_fields"):  # entry, posting
            names = value._fields  # pyright: ignore[reportAttributeAccessIssue] -- namedtuple checked above
            return type(value)(
                *[self.field(k, v, free) for k, v in zip(names, value, strict=True)]
            )
        if isinstance(value, dict):
            return {k: self.field(k, v, free) for k, v in value.items()}
        if isinstance(value, list | tuple | frozenset | set):
            return type(value)(self(v, free) for v in value)
        return value


def _sources(
    entries: list[Any], errors: list[Any], options: dict[str, Any]
) -> set[str]:
    """Every file the load read: includes, and the file of each entry and error.

    An encrypted include is parsed from a decrypted string, so it is missing
    from options["include"]; its entries still name it.
    """
    files = set(options.get("include", []))
    for item in [*entries, *(e.source for e in errors if e.source)]:
        meta = item.meta if hasattr(item, "meta") else item
        filename = meta.get("filename") if meta else None
        if filename and not filename.startswith("<"):
            files.add(filename)
    return files


def _watched(root: Path, sources: Iterable[str]) -> list[str]:
    """The source files, and every folder that a new source file could appear in.

    A folder's mtime changes when a file is added to it, so a new file that
    matches an include pattern causes a reload, also in a folder that is still
    empty. That is every folder under the ledger folder except hidden ones
    (such as .git), and the folders of the sources.
    """
    paths = set(sources)
    for folder, subfolders, _ in os.walk(root):
        subfolders[:] = [name for name in subfolders if not name.startswith(".")]
        paths.add(folder)
    for source in sources:
        folder = Path(source).parent
        while folder.is_relative_to(root) and folder != root:
            paths.add(str(folder))
            folder = folder.parent
    return sorted(paths)


def _signature(paths: Iterable[str]) -> str:
    parts = []
    for path in sorted(paths):
        try:
            stat = os.stat(path)
            parts.append(f"{path}\0{stat.st_mtime_ns}\0{stat.st_size}")
        except OSError:
            parts.append(f"{path}\0missing")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _changed_since(paths: Iterable[str], started_ns: int) -> bool:
    for path in paths:
        try:
            if os.stat(path).st_mtime_ns >= started_ns:
                return True
        except OSError:
            return True
    return False


def hash_file(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@contextmanager
def _gc_paused() -> Iterator[None]:
    """A load only adds objects, so garbage collection finds nothing to free and
    costs about a sixth of the load time."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


@_gc_paused()
def load_raw(path: Path, extra: str | None = None) -> RawLoad:
    """Load the ledger with Beancount, unchanged; extra is more ledger text,
    read as a second source in memory (its entries are named "<string>").

    Raises LedgerUnavailable for a refusal.
    """
    if not path.is_file():
        raise LedgerUnavailable(
            f"The ledger file {path.name!r} does not exist or is not a file. "
            "Check BEANCOUNT_FILE."
        )
    root = Path(os.path.realpath(path)).parent
    sources_in: list[tuple[str, bool]] = [(str(path), True)]
    if extra is not None:
        sources_in.append((extra, False))
    # loader._load is private: it is the cache-free loader that Fava uses.
    entries, errors, options = loader._load(sources_in, None, None, None)
    sources = sorted(_sources(entries, errors, options))
    inside = [s for s in sources if Path(os.path.realpath(s)).is_relative_to(root)]
    if len(inside) < len(sources):
        raise LedgerUnavailable(
            f"The ledger includes {len(sources) - len(inside)} file(s) outside the "
            "ledger folder. bean-mcp serves only files in the folder of the main "
            "ledger file; move them or remove the include.",
            watched=_watched(root, inside),
        )
    return RawLoad(
        root=root,
        entries=entries,
        errors=errors,
        options=options,
        sources=tuple(sources),
        file_hashes={source: hash_file(source) for source in sources},
    )


@_gc_paused()
def load_snapshot(path: Path, masked: bool) -> tuple[Snapshot, list[str]]:
    """Load, check and serve the ledger; also return the paths to watch.

    Raises LedgerUnavailable for a refusal.
    """
    raw = load_raw(path)
    watched = _watched(raw.root, raw.sources)
    view = View(raw.root, masked)
    snapshot = Snapshot(
        entries=view(raw.entries),
        errors=view(raw.errors),
        options=view(raw.options),
        sources=raw.sources,
        revision=_signature(watched)[:12],
        error_records=raw.error_records,
        file_hashes=raw.file_hashes,
    )
    return snapshot, watched


class Ledger:
    """Holds the current snapshot. Thread-safe; tools call get() from worker threads.

    A load is tried again only when the watched files change, so a ledger
    that fails to load is not reloaded on every call.
    """

    def __init__(
        self, path: Path | None, masked: bool = True, setup_error: str | None = None
    ) -> None:
        self._path = path
        self._masked = masked
        self._setup_error = setup_error
        self._lock = threading.Lock()
        self._snapshot: Snapshot | None = None
        self._refusal: str | None = None
        self._watched: list[str] = []
        self._tried: str | None = None

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def masked(self) -> bool:
        return self._masked

    def start(self) -> None:
        """Start the first load in the background; the server lists tools at once."""
        if self._path is not None:
            threading.Thread(
                target=self._get_quietly, name="bean-mcp-load", daemon=True
            ).start()

    def _get_quietly(self) -> None:
        try:
            self.get()
        except LedgerUnavailable:
            pass  # each tool call reports it

    def get(self) -> Snapshot:
        if self._path is None:
            raise LedgerUnavailable(self._setup_error or "No ledger is set.")
        with self._lock:
            if self._tried is None:
                self._load()
            elif _signature(self._watched) != self._tried:
                time.sleep(SETTLE_SECONDS)
                self._load()
            return self._served()

    def reload(self) -> Snapshot:
        """Load now, also when no file looks changed. The write path calls it."""
        if self._path is None:
            raise LedgerUnavailable(self._setup_error or "No ledger is set.")
        with self._lock:
            self._load()
            return self._served()

    def _served(self) -> Snapshot:
        if self._refusal is not None:
            raise LedgerUnavailable(self._refusal)
        assert self._snapshot is not None
        return self._snapshot

    def _load(self) -> None:
        """Load and keep the result. The collector leaves the served ledger
        alone between loads: a pass over a large one stops a call for about
        half a second."""
        assert self._path is not None
        known = self._watched or [str(self._path)]
        before = _signature(known)
        gc.unfreeze()
        try:
            snapshot, watched, after = self._load_stable()
        except _Unstable:
            message = "The ledger files changed during each load"
            if self._snapshot is None:
                self._refusal = f"{message}; try again."
            else:
                reload_error = f"{message}; this is the previous load."
                self._snapshot = replace(self._snapshot, reload_error=reload_error)
            self._tried = None  # the next call loads again
        except LedgerUnavailable as exc:
            self._snapshot, self._refusal = None, str(exc)
            if exc.watched:
                self._watched, self._tried = exc.watched, _signature(exc.watched)
            else:
                self._watched, self._tried = known, before
        except Exception as exc:  # beancount or a plugin crashed
            name = type(exc).__name__
            if self._snapshot is None:
                self._refusal = f"The ledger could not be loaded ({name})."
            else:
                message = f"The last reload failed ({name}); this is the previous load."
                self._snapshot = replace(self._snapshot, reload_error=message)
            self._watched, self._tried = known, before
        else:
            self._snapshot, self._refusal = snapshot, None
            self._watched, self._tried = watched, after
        gc.collect()
        gc.freeze()

    def _load_stable(self) -> tuple[Snapshot, list[str], str]:
        """Load until no file changed during the load, a few times at most.

        Returns the signature taken before the stability check, so a save after
        the check still causes a reload on the next call. Raises _Unstable when
        the files kept changing: a load that saw a change is never served.
        """
        assert self._path is not None
        attempt = 1
        while True:
            known = self._watched or [str(self._path)]
            before = _signature(known)
            started_ns = time.time_ns()
            snapshot, watched = load_snapshot(self._path, self._masked)
            after = _signature(watched)
            if _signature(known) == before and not _changed_since(watched, started_ns):
                return snapshot, watched, after
            if attempt == LOAD_ATTEMPTS:
                raise _Unstable
            attempt += 1
            time.sleep(SETTLE_SECONDS)
