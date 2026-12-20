# SPDX-License-Identifier: GPL-2.0-or-later
"""The clients of HTTP mode: a name and a token each. The file holds only hashes.

A fast hash is enough because --new-token makes each token from 32 random bytes;
it would not protect a password.
"""

import hashlib
import re
import secrets
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(client: str) -> tuple[str, str]:
    """A new token and its line for the token file."""
    if not NAME.fullmatch(client):
        raise ValueError(
            f"{client!r} is not a client name: use 1 to 64 letters, digits, '.', "
            "'_' or '-'"
        )
    token = secrets.token_urlsafe(32)
    return token, f"{client} {_hash(token)}"


class Clients:
    """The clients in a token file; ValueError says what is wrong with the file.

    The lookup by hash needs no constant-time compare: nobody can choose the
    hash of a token, so the time of a lookup tells nothing useful.
    """

    def __init__(self, path: Path) -> None:
        self._names: dict[str, str] = {}
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"cannot read the token file: {exc}") from None
        for number, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            name, _, digest = line.strip().partition(" ")
            if not NAME.fullmatch(name) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError(
                    f"line {number} of {path} is not a line that --new-token printed "
                    "(a name and the SHA-256 of a token)"
                )
            self._names[digest] = name
        if not self._names:
            raise ValueError(
                f"{path} has no clients. Run --new-token NAME and put the line that "
                "it prints in the file"
            )

    def __str__(self) -> str:
        return ", ".join(sorted(set(self._names.values())))

    def find(self, token: str) -> str | None:
        """The name of the client that has this token."""
        return self._names.get(_hash(token))
