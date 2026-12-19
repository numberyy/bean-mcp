# SPDX-License-Identifier: GPL-2.0-or-later
"""Append new entries to one file of the ledger: preview, then add.

The preview reads only. It prints the entries (see entries.py), loads the
ledger with the text as a second source in memory, and gives a digest only
when the text adds no new ledger error. The add takes that text and digest,
appends the text under a lock on the ledger folder, and reloads the ledger.

The digest is an HMAC, with a key made for each Writer, of the text, the
target file and the content of every ledger file. So an add goes through only
for a text that this Writer checked on the same files.

Plain Python: no MCP types, so other programs can use it as a library.
"""

import fcntl
import hashlib
import hmac
import os
import secrets
import stat
import tempfile
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from beancount.core import data
from beancount.parser import parser

from bean_mcp.entries import Entry, WriteRefused, parse, render, without_position
from bean_mcp.ledger import (
    ErrorRecord,
    Ledger,
    LedgerUnavailable,
    Snapshot,
    View,
    load_raw,
)

# The name Beancount gives the text when it is a second source in memory.
_IN_MEMORY = "<string>"
_CHANGED = "The ledger files changed after the preview; preview again."


@dataclass(frozen=True)
class NewError:
    """A ledger error that the new text adds, in the served view."""

    file: str | None
    line: int | None
    message: str


@dataclass(frozen=True)
class Preview:
    text: str
    target: str
    new_errors: list[NewError]
    digest: str | None  # None when the text adds an error: it cannot be added


@dataclass(frozen=True)
class Added:
    entry_ids: list[str]
    revision: str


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


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@contextmanager
def _locked(folder: Path) -> Iterator[None]:
    """An exclusive flock on the folder itself: no lock file, and no lock on a
    file that the replace swaps out. Advisory: editors do not take it."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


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
    path, fsync the folder."""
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
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


class Writer:
    """Previews and adds new entries at the end of one file of a ledger.

    target is the file that receives new entries. It must be in the ledger
    folder, included by the ledger, and not the main file.
    """

    def __init__(self, ledger: Ledger, target: Path) -> None:
        self._ledger = ledger
        self._target = target
        self._key = secrets.token_bytes(32)

    def preview(self, entries: Sequence[Entry]) -> Preview:
        """Check the entries without writing. Raises WriteRefused or
        LedgerUnavailable."""
        text, parsed = render(entries)
        snapshot = self._ledger.get()
        target = self._find_target(snapshot)
        old = target.real.read_bytes()
        append = _Append.of(old, text)
        self._check_in_place(append, parsed)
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
            NewError(
                file=target.shown
                if r.filename == _IN_MEMORY
                else view.path(r.filename),
                line=r.lineno,
                message=view.text(r.message, free=True),
            )
            for r in added
        ]
        digest = None
        if not new_errors:
            digest = self._digest(text, target, snapshot.file_hashes)
        return Preview(text, target.shown, new_errors, digest)

    def add(self, text: str, digest: str) -> Added:
        """Append text from a preview with no new errors. Raises WriteRefused
        or LedgerUnavailable."""
        parsed = parse(text)
        snapshot = self._ledger.get()
        target = self._find_target(snapshot)
        self._check_digest(text, digest, target, snapshot, self._contents(snapshot))
        with _locked(self._root()):
            contents = self._contents(snapshot)
            self._check_digest(text, digest, target, snapshot, contents)
            append = _Append.of(contents[target.name], text)
            replace_file(target.real, append.new)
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
        real = Path(os.path.realpath(self._target))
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
        exactly what was written."""
        try:
            after = self._ledger.reload()
        except LedgerUnavailable as exc:
            problem = f"the reload failed ({exc})"
        else:
            ids, problem = self._compare(before, after, target, append, parsed)
            if problem is None:
                return Added(ids, after.revision)
        if target.real.read_bytes() != append.new:
            raise WriteRefused(
                f"The text was appended, but {problem}. The write file changed "
                "again since, so the old text was not put back: check the file."
            )
        replace_file(target.real, append.old)
        try:
            self._ledger.reload()
        except LedgerUnavailable as exc:
            problem += f"; after the put-back the ledger is refused: {exc}"
        raise WriteRefused(f"The add was undone: {problem}.")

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
        found: dict[tuple[str, int], int] = {}
        for i, entry in enumerate(after.entries):
            if entry.meta.get("filename") == target.shown:
                found.setdefault((type(entry).__name__, entry.meta["lineno"]), i)
        expected = [
            (type(e).__name__, e.meta["lineno"] + append.offset) for e in parsed
        ]
        missing = [key for key in expected if key not in found]
        if missing:
            return [], f"the reload does not show {len(missing)} of the new entries"
        added = _added_errors(before.error_records, after.error_records)
        if added:
            return [], f"the reload shows {len(added)} new ledger error(s)"
        return [after.entry_ids[found[key]] for key in expected], None
