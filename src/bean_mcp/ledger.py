# SPDX-License-Identifier: GPL-2.0-or-later
"""One immutable snapshot of the ledger, reloaded when its files change.

Loads with beancount's private loader._load, as Fava does, so no pickle cache
is read or written and a read-only mount works. A tool call that finds the
files changed waits for the reload; it never sees a half-loaded ledger.
"""

import hashlib
import os
import threading
import time
from collections import Counter
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any

from beancount import loader
from beancount.core import compare, data
from beancount.core.prices import PriceMap, build_price_map

# git-sync jobs write several files; wait this long after a change is seen.
SETTLE_SECONDS = 0.3


class LedgerUnavailable(Exception):
    """The ledger cannot be served. The message is safe to show to the model."""


@dataclass(frozen=True)
class Snapshot:
    root: Path
    entries: list[data.Directive]
    errors: list[Any]
    options: dict[str, Any]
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

    def relative(self, filename: str | None) -> str | None:
        """A file name relative to the ledger folder; never an absolute path."""
        if not filename or filename.startswith("<"):
            return filename
        try:
            return str(Path(os.path.realpath(filename)).relative_to(self.root))
        except ValueError:
            return Path(filename).name


def _outside_root(root: Path, files: list[str]) -> list[str]:
    return [f for f in files if not Path(os.path.realpath(f)).is_relative_to(root)]


def load_snapshot(path: Path) -> Snapshot:
    """Load and check the ledger. Raises LedgerUnavailable for a refusal."""
    if not path.is_file():
        raise LedgerUnavailable(
            f"The ledger file {path.name!r} does not exist or is not a file. "
            "Check BEANCOUNT_FILE."
        )
    root = Path(os.path.realpath(path)).parent
    # loader._load is private: it is the cache-free loader that Fava uses.
    entries, errors, options = loader._load([(str(path), True)], None, None, None)
    outside = _outside_root(root, options.get("include", []))
    if outside:
        raise LedgerUnavailable(
            f"The ledger includes {len(outside)} file(s) outside the ledger folder. "
            "bean-mcp serves only files in the folder of the main ledger file; "
            "move them or remove the include."
        )
    revision = hashlib.sha256(str(options.get("input_hash")).encode()).hexdigest()[:12]
    return Snapshot(
        root=root, entries=entries, errors=errors, options=options, revision=revision
    )


class Ledger:
    """Holds the current snapshot. Thread-safe; tools call get() from worker threads.

    A load is tried again only when the files give a new input hash, so a
    ledger that fails to load is not reloaded on every call.
    """

    def __init__(self, path: Path | None, setup_error: str | None = None) -> None:
        self._path = path
        self._setup_error = setup_error
        self._lock = threading.Lock()
        self._snapshot: Snapshot | None = None
        self._refusal: str | None = None
        self._files: list[str] = []
        self._tried_hash: str | None = None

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
            if self._tried_hash is None:
                self._load()
            elif loader.compute_input_hash(self._files) != self._tried_hash:
                time.sleep(SETTLE_SECONDS)
                self._load()
            if self._refusal is not None:
                raise LedgerUnavailable(self._refusal)
            assert self._snapshot is not None
            return self._snapshot

    def _load(self) -> None:
        assert self._path is not None
        try:
            snapshot = load_snapshot(self._path)
            self._snapshot, self._refusal = snapshot, None
            self._files = snapshot.options["include"]
        except LedgerUnavailable as exc:
            self._snapshot, self._refusal = None, str(exc)
            self._files = [str(self._path)]
        except Exception as exc:  # beancount or a plugin crashed
            name = type(exc).__name__
            if self._snapshot is None:
                self._refusal = f"The ledger could not be loaded ({name})."
                self._files = [str(self._path)]
            else:
                message = f"The last reload failed ({name}); this is the previous load."
                self._snapshot = replace(self._snapshot, reload_error=message)
        self._tried_hash = loader.compute_input_hash(self._files)
