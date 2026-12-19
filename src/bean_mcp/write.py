# SPDX-License-Identifier: GPL-2.0-or-later
"""Append new entries to one file of the ledger: preview, then add.

The preview reads only. It prints the entries (see entries.py), loads the
ledger with the text as a second source in memory, and gives a digest only
when the text adds no new ledger error. The add takes that text and digest,
appends the text under a lock on the ledger folder, and reloads the ledger.

The digest is an HMAC, with a key made for each Writer, of the text, the
target file and the content of every ledger file. So an add goes through only
for a text that this Writer checked on the same files.

Plain Python: no MCP types, so other programs can use it as a library. The
results are pydantic models, as in tasks.py.
"""

import fcntl
import hashlib
import hmac
import os
import secrets
import stat
import tempfile
import threading
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from beancount.core import data
from beancount.core.inventory import Inventory
from beancount.parser import parser
from pydantic import Field

from bean_mcp.entries import Entry, WriteRefused, parse, render, without_position
from bean_mcp.ledger import (
    ErrorRecord,
    Ledger,
    LedgerUnavailable,
    Snapshot,
    View,
    content_hash,
    load_raw,
)
from bean_mcp.money import AccountAmounts
from bean_mcp.tasks import LedgerError, Result, envelope, units_by_currency

# The name Beancount gives the text when it is a second source in memory.
_IN_MEMORY = "<string>"
_CHANGED = "The ledger files changed after the preview; preview again."
# One bad entry can break every later balance assertion.
MAX_SHOWN_ERRORS = 20


class Preview(Result):
    text: str = Field(description="The new entries, as they will be written.")
    file: str = Field(description="The write file, relative to the ledger folder.")
    line: int = Field(description="The line of the file where the text will start.")
    balance_changes: list[AccountAmounts] = Field(
        description="What the new transactions add to each account, as units per "
        "currency."
    )
    duplicates: list[str] = Field(
        description="Entry ids of existing entries that say the same as a new "
        "entry. Ask the user before you add a duplicate."
    )
    new_error_count: int = Field(
        description="Ledger errors that the new entries cause."
    )
    new_errors: list[LedgerError] = Field(
        description=f"The first {MAX_SHOWN_ERRORS} of them."
    )
    digest: str | None = Field(
        description="For beancount_add_entries. Null when there are new errors: "
        "the text cannot be added."
    )


class Added(Result):
    entry_ids: list[str] = Field(
        description="The new entries, for beancount_get_entry."
    )
    file: str = Field(description="The write file, relative to the ledger folder.")
    line: int = Field(description="The line of the file where the text starts.")


@dataclass(frozen=True)
class _Target:
    name: str  # the path as Beancount names it in its sources
    real: Path
    shown: str


@dataclass(frozen=True)
class _Append:
    """The target file before and after the append."""

    old: bytes
    new: bytes
    written: str  # the new text in the file's own line endings
    offset: int  # the lines before the new text

    @classmethod
    def of(cls, old: bytes, text: str) -> "_Append":
        first = old.find(b"\n")
        eol = "\r\n" if first > 0 and old[first - 1 : first] == b"\r" else "\n"
        ending = eol if old and not old.endswith(b"\n") else ""
        prefix = old + (ending + eol).encode()  # then one blank line
        written = text.replace("\n", eol)
        return cls(old, prefix + written.encode(), written, prefix.count(b"\n"))

    def find(
        self,
        entries: Sequence[data.Directive],
        filename: str,
        parsed: Sequence[data.Directive],
    ) -> list[int | None]:
        """Where each parsed entry of the new text is in the entries of a load:
        the first of its type at its line (a plugin can add others there)."""
        found: dict[tuple[str, int], int] = {}
        for i, entry in enumerate(entries):
            if entry.meta.get("filename") == filename:
                found.setdefault((type(entry).__name__, entry.meta["lineno"]), i)
        return [
            found.get((type(e).__name__, e.meta["lineno"] + self.offset))
            for e in parsed
        ]


def _key(record: ErrorRecord) -> tuple[object, ...]:
    """An error in a ledger file is known by its type, file and line: only the
    end of one file changes, so the lines of existing entries do not move. An
    error on the text in memory is known by its type and message."""
    name = record.filename
    if name is not None and not name.startswith("<"):
        return (record.kind, name, record.lineno)
    return (record.kind, record.message)


def _added_errors(
    before: Sequence[ErrorRecord], after: Sequence[ErrorRecord]
) -> list[ErrorRecord]:
    """The errors of after that before does not have, compared as counts."""
    extra = Counter(_key(r) for r in after)
    extra.subtract(_key(r) for r in before)
    added = []
    for record in after:
        if extra[_key(record)] > 0:
            extra[_key(record)] -= 1
            added.append(record)
    return added


def _balance_changes(entries: Sequence[data.Directive]) -> list[AccountAmounts]:
    changes: dict[str, Inventory] = defaultdict(Inventory)
    for entry in entries:
        if isinstance(entry, data.Transaction):
            for posting in entry.postings:
                changes[posting.account].add_position(posting)
    return [
        AccountAmounts(account=account, amounts=units_by_currency(changes[account]))
        for account in sorted(changes)
    ]


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@contextmanager
def _locked(folder: Path) -> Iterator[None]:
    """An exclusive flock on the folder itself: no lock file, and no lock on a
    file that the replace swaps out. Advisory: editors do not take it."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError as exc:
        raise WriteRefused(_not_written(exc)) from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:
            raise WriteRefused(_not_written(exc)) from None
        yield
    finally:
        os.close(fd)


def _not_written(exc: OSError) -> str:
    return f"The write file could not be written ({exc.strerror}); nothing was added."


def _copy_xattrs(source: Path, fd: int) -> None:
    if not hasattr(os, "listxattr"):  # macOS: Python has no xattr calls there
        return
    present = set(os.listxattr(fd))
    for name in os.listxattr(source):
        value = os.getxattr(source, name)
        if name not in present or os.getxattr(fd, name) != value:
            os.setxattr(fd, name, value)


def replace_file(path: Path, content: bytes) -> None:
    """Write content to path atomically: a hidden temporary file in the same
    folder with the mode and extended attributes of path, fsync, rename over
    path. After an error, path is as it was. sync_folder must follow."""
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fchmod(f.fileno(), mode)
            _copy_xattrs(path, f.fileno())
            os.fsync(f.fileno())
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def sync_folder(folder: Path) -> None:
    """Make a rename in the folder safe against a power loss."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Writer:
    """Previews and adds new entries at the end of one file of a ledger.

    target is the file that receives new entries, as a path from the ledger
    folder or an absolute path. It must be in the ledger folder, included by
    the ledger, and not the main file.
    """

    def __init__(self, ledger: Ledger, target: Path | None) -> None:
        self._ledger = ledger
        self._target = target
        self._key = secrets.token_bytes(32)
        # Each preview loads the whole ledger: one at a time bounds the memory.
        self._preview_lock = threading.Lock()

    def preview(self, entries: Sequence[Entry]) -> Preview:
        """Check the entries without writing. Raises WriteRefused or
        LedgerUnavailable."""
        text, parsed = render(entries)
        snapshot = self._ledger.get()
        target = self._find_target(snapshot)
        old = self._contents(snapshot)[target.name]
        append = _Append.of(old, text)
        self._check_in_place(append, parsed)
        with self._preview_lock:
            raw = load_raw(self._main(), extra="\n" * append.offset + append.written)
        if (
            raw.file_hashes != snapshot.file_hashes
            or _hash(old) != snapshot.file_hashes[target.name]
        ):
            self._ledger.reload()
            raise WriteRefused(
                "The ledger files changed during the preview; try again."
            )
        added = _added_errors(snapshot.error_records, raw.error_records)
        view = self._view()
        new_errors = [
            LedgerError(
                file=target.shown
                if r.filename == _IN_MEMORY
                else view.path(r.filename),
                line=r.lineno,
                message=view.message(r.message),
            )
            for r in added[:MAX_SHOWN_ERRORS]
        ]
        new = [
            view(raw.entries[i])
            for i in append.find(raw.entries, _IN_MEMORY, parsed)
            if i is not None
        ]
        hashes = {content_hash(entry) for entry in new}
        return Preview(
            **envelope(snapshot),
            text=text,
            file=target.shown,
            line=append.offset + 1,
            balance_changes=_balance_changes(new),
            duplicates=[i for i in snapshot.entry_ids if i.split("-")[0] in hashes],
            new_error_count=len(added),
            new_errors=new_errors,
            digest=None if added else self._digest(text, target, snapshot.file_hashes),
        )

    def add(self, text: str, digest: str) -> Added:
        """Append text from a preview with no new errors. Raises WriteRefused
        or LedgerUnavailable. The last line end of the text can be missing: the
        markdown half of a result does not show it."""
        text = text.rstrip("\n") + "\n"
        snapshot = self._ledger.get()
        target = self._find_target(snapshot)
        self._check_digest(text, digest, target, snapshot, self._contents(snapshot))
        parsed = parse(text)
        with _locked(self._root()):
            contents = self._contents(snapshot)
            self._check_digest(text, digest, target, snapshot, contents)
            append = _Append.of(contents[target.name], text)
            try:
                replace_file(target.real, append.new)
            except OSError as exc:
                raise WriteRefused(_not_written(exc)) from None
            return self._confirm(snapshot, target, append, parsed)

    def _main(self) -> Path:
        path = self._ledger.path
        assert path is not None  # Ledger.get() refuses a ledger with no path
        return path

    def _root(self) -> Path:
        return Path(os.path.realpath(self._main())).parent

    def _view(self) -> View:
        return View(self._root(), self._ledger.masked)

    def _find_target(self, snapshot: Snapshot) -> _Target:
        if self._target is None:
            raise WriteRefused(
                "No write file is set. Set BEAN_MCP_WRITE_FILE (or --write-file) "
                "to a file that the ledger includes, then restart the server."
            )
        real = Path(os.path.realpath(self._root() / self._target))
        name = self._target.name
        if not real.is_relative_to(self._root()):
            raise WriteRefused(
                f"The write file {name!r} is not in the ledger folder; "
                "name a file in the folder of the main ledger file."
            )
        if real == Path(os.path.realpath(self._main())):
            raise WriteRefused(
                "The write file is the main ledger file; name a file that "
                "the main file includes."
            )
        names = [s for s in snapshot.sources if Path(os.path.realpath(s)) == real]
        if not names:
            raise WriteRefused(
                f"The ledger does not include the write file {name!r}; "
                "create it and add an include line for it to the ledger."
            )
        return _Target(names[0], real, self._view().path(names[0]))

    @staticmethod
    def _check_in_place(append: _Append, parsed: list[data.Directive]) -> None:
        """Parse the target file as it will be: the new text must read as the
        same entries there (an open pushtag, for example, would change them)."""
        try:
            whole = append.new.decode()
        except UnicodeDecodeError:
            raise WriteRefused("The write file is not UTF-8 text.") from None
        entries, errors, _ = parser.parse_string(whole)
        region = [e for e in entries if e.meta["lineno"] > append.offset]
        if any((e.source or {}).get("lineno", 0) > append.offset for e in errors) or [
            without_position(e) for e in region
        ] != [without_position(e) for e in parsed]:
            raise WriteRefused(
                "At the end of the write file the text would read as other "
                "entries (an open pushtag or pushmeta, or line endings); fix "
                "the end of the file."
            )

    def _contents(self, snapshot: Snapshot) -> dict[str, bytes]:
        try:
            return {source: Path(source).read_bytes() for source in snapshot.sources}
        except OSError:
            raise WriteRefused(_CHANGED) from None

    def _check_digest(
        self,
        text: str,
        digest: str,
        target: _Target,
        snapshot: Snapshot,
        contents: dict[str, bytes],
    ) -> None:
        hashes = {source: _hash(content) for source, content in contents.items()}
        if hashes != snapshot.file_hashes:
            self._ledger.reload()  # the served load is older than the files
            raise WriteRefused(_CHANGED)
        expected = self._digest(text, target, hashes)
        if not hmac.compare_digest(digest.encode(), expected.encode()):
            raise WriteRefused(
                "The digest does not match this text and these ledger files; "
                "preview the entries again and use the new text and digest."
            )

    def _digest(self, text: str, target: _Target, hashes: dict[str, str]) -> str:
        mac = hmac.new(self._key, digestmod=hashlib.sha256)
        for part in [
            text,
            str(target.real),
            *sorted(f"{h} {s}" for s, h in hashes.items()),
        ]:
            encoded = part.encode()
            mac.update(len(encoded).to_bytes(8, "big") + encoded)
        return mac.hexdigest()

    def _confirm(
        self,
        before: Snapshot,
        target: _Target,
        append: _Append,
        parsed: list[data.Directive],
    ) -> Added:
        """Reload; on a failure put the old bytes back if the file still holds
        exactly what was written. The new text is in the file here, so no error
        may leave without a word on what the file holds."""
        try:
            sync_folder(target.real.parent)
            after = self._ledger.reload()
        except OSError as exc:
            problem = f"the disk reported an error ({exc.strerror})"
        except LedgerUnavailable as exc:
            problem = f"the reload failed ({exc})"
        else:
            ids, problem = self._compare(before, after, target, append, parsed)
            if problem is None:
                return Added(
                    **envelope(after),
                    entry_ids=ids,
                    file=target.shown,
                    line=append.offset + 1,
                )
        raise WriteRefused(self._put_back(target, append, problem))

    def _put_back(self, target: _Target, append: _Append, problem: str) -> str:
        """Put the old bytes back; return what happened and what the file holds."""
        try:
            if target.real.read_bytes() != append.new:
                return (
                    f"The text was appended, but {problem}. The write file changed "
                    "again since, so the old text was not put back: check the file."
                )
            replace_file(target.real, append.old)
        except OSError as exc:
            return (
                f"The text was appended, but {problem}. The old text could not be "
                f"put back ({exc.strerror}): check the file."
            )
        undone = f"The add was undone: {problem}"
        try:
            sync_folder(target.real.parent)
            self._ledger.reload()
        except OSError as exc:
            undone += (
                f"; the disk reported an error on the put-back too ({exc.strerror}): "
                "check the file"
            )
        except LedgerUnavailable as exc:
            undone += f"; after the put-back the ledger is refused: {exc}"
        return f"{undone}."

    @staticmethod
    def _compare(
        before: Snapshot,
        after: Snapshot,
        target: _Target,
        append: _Append,
        parsed: list[data.Directive],
    ) -> tuple[list[str], str | None]:
        """The ids of the new entries in the reload, and what is wrong, if anything."""
        if after.reload_error:
            return [], f"the reload failed ({after.reload_error})"
        found = append.find(after.entries, target.shown, parsed)
        ids = [after.entry_ids[i] for i in found if i is not None]
        if len(ids) < len(parsed):
            missing = len(parsed) - len(ids)
            return [], f"the reload does not show {missing} of the new entries"
        added = _added_errors(before.error_records, after.error_records)
        if added:
            return [], f"the reload shows {len(added)} new ledger error(s)"
        return ids, None
