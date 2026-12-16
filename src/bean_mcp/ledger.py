# SPDX-License-Identifier: GPL-2.0-or-later
"""One immutable snapshot of the ledger, reloaded when its files change.

Loads with beancount's private loader._load, as Fava does, so no pickle cache
is read or written and a read-only mount works. A tool call that finds the
files changed waits for the reload; it never sees a half-loaded ledger.

Each load is turned into a served view: every text is masked (when masking is
on) and every path is relative to the ledger folder. BQL and all tools see
only this view, so no query, error or column name can reach the original text.
"""

import datetime
import hashlib
import os
import threading
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any

from beancount import loader
from beancount.core import compare, data
from beancount.core.amount import Amount
from beancount.core.position import Cost, CostSpec
from beancount.core.prices import PriceMap, build_price_map

from bean_mcp.serialize import mask

# git-sync jobs write several files; wait this long after a change is seen.
SETTLE_SECONDS = 0.3
# A load is tried this many times while the files keep changing under it.
LOAD_ATTEMPTS = 3


class LedgerUnavailable(Exception):
    """The ledger cannot be served. The message is safe to show to the model."""


@dataclass(frozen=True)
class Snapshot:
    """The served view of one load. sources holds absolute paths: never output it."""

    entries: list[data.Directive]
    errors: list[Any]
    options: dict[str, Any]
    sources: tuple[str, ...]
    revision: str
    reload_error: str | None = None

    @cached_property
    def price_map(self) -> PriceMap:
        return build_price_map(self.entries)

    @cached_property
    def entry_ids(self) -> list[str]:
        """Stable ids: a hash of each entry's content (not line) and an ordinal."""
        seen: Counter[str] = Counter()
        ids = []
        for entry in self.entries:
            digest = compare.hash_entry(entry, exclude_meta=True)[:12]
            ids.append(f"{digest}-{seen[digest]}")
            seen[digest] += 1
        return ids


# Values that hold only numbers, dates and currency codes: nothing to mask.
_NO_TEXT = (Decimal, datetime.date, int, Amount, Cost, CostSpec)


class _View:
    """Makes the served view of loaded values: masked text, relative paths."""

    def __init__(self, root: Path, masked: bool) -> None:
        self.prefix = str(root) + os.sep
        self.masked = masked
        self._texts: dict[str, str] = {}  # most texts repeat: accounts, files, payees

    def path(self, value: Any) -> Any:
        if not isinstance(value, str) or value.startswith("<"):
            return value
        if value.startswith(self.prefix):
            return self.text(value[len(self.prefix) :])
        return self.text(Path(value).name)

    def text(self, value: str) -> str:
        served = self._texts.get(value)
        if served is None:
            served = value.replace(self.prefix, "")
            served = mask(served) if self.masked else served
            self._texts[value] = served
        return served

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if value is None or isinstance(value, _NO_TEXT):
            return value
        if isinstance(value, tuple) and hasattr(value, "_fields"):  # entry, posting
            fields = {
                k: self.path(v) if k == "filename" else self(v)
                for k, v in value._asdict().items()  # pyright: ignore[reportAttributeAccessIssue] -- namedtuple checked above
            }
            return type(value)(**fields)
        if isinstance(value, dict):
            return {
                k: self.path(v) if k == "filename" else self(v)
                for k, v in value.items()
            }
        if isinstance(value, list | tuple):
            return type(value)(self(v) for v in value)
        if isinstance(value, frozenset | set):
            return type(value)(self(v) for v in value)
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
    """The source files, and each folder from theirs up to the ledger folder.

    A folder's mtime changes when a file is added to it, so a new file that
    matches an include pattern causes a reload.
    """
    paths = set(sources) | {str(root)}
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


def load_snapshot(path: Path, masked: bool) -> tuple[Snapshot, list[str]]:
    """Load, check and serve the ledger; also return the paths to watch.

    Raises LedgerUnavailable for a refusal.
    """
    if not path.is_file():
        raise LedgerUnavailable(
            f"The ledger file {path.name!r} does not exist or is not a file. "
            "Check BEANCOUNT_FILE."
        )
    root = Path(os.path.realpath(path)).parent
    # loader._load is private: it is the cache-free loader that Fava uses.
    entries, errors, options = loader._load([(str(path), True)], None, None, None)
    sources = sorted(_sources(entries, errors, options))
    outside = [s for s in sources if not Path(os.path.realpath(s)).is_relative_to(root)]
    if outside:
        raise LedgerUnavailable(
            f"The ledger includes {len(outside)} file(s) outside the ledger folder. "
            "bean-mcp serves only files in the folder of the main ledger file; "
            "move them or remove the include."
        )
    watched = _watched(root, sources)
    view = _View(root, masked)
    snapshot = Snapshot(
        entries=view(entries),
        errors=view(errors),
        options=view(options),
        sources=tuple(sources),
        revision=_signature(watched)[:12],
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
            if self._refusal is not None:
                raise LedgerUnavailable(self._refusal)
            assert self._snapshot is not None
            return self._snapshot

    def _load(self) -> None:
        assert self._path is not None
        stable = True
        try:
            snapshot, watched, stable = self._load_stable()
            self._snapshot, self._refusal, self._watched = snapshot, None, watched
        except LedgerUnavailable as exc:
            self._snapshot, self._refusal = None, str(exc)
            self._watched = [str(self._path)]
        except Exception as exc:  # beancount or a plugin crashed
            name = type(exc).__name__
            if self._snapshot is None:
                self._refusal = f"The ledger could not be loaded ({name})."
                self._watched = [str(self._path)]
            else:
                message = f"The last reload failed ({name}); this is the previous load."
                self._snapshot = replace(self._snapshot, reload_error=message)
        # After an unstable load, the next call loads again.
        self._tried = _signature(self._watched) if stable else None

    def _load_stable(self) -> tuple[Snapshot, list[str], bool]:
        """Load until no file changed during the load, a few times at most."""
        assert self._path is not None
        attempt = 1
        while True:
            known = self._watched or [str(self._path)]
            before = _signature(known)
            started_ns = time.time_ns()
            snapshot, watched = load_snapshot(self._path, self._masked)
            if _signature(known) == before and not _changed_since(watched, started_ns):
                return snapshot, watched, True
            if attempt == LOAD_ATTEMPTS:
                message = (
                    "The files changed during each load; this load may be incomplete."
                )
                return replace(snapshot, reload_error=message), watched, False
            attempt += 1
            time.sleep(SETTLE_SECONDS)
