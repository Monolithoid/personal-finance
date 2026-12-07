"""The accounts the owner lets in, besides their own, each with its own data folder.

Kept in a file of its own at the root of the data folder, not in a ledger: restoring a
backup must not let a removed guest back in.
"""

from __future__ import annotations

import json
import os
import re
import secrets

from .store import root_dir

FILE = "guests.json"
MAX_GUESTS = 20
# A guest email names a folder: nothing that could leave it.
_EMAIL = re.compile(r"[a-z0-9_%+-]+(\.[a-z0-9_%+-]+)*@[a-z0-9-]+(\.[a-z0-9-]+)+")


class UnreadableList(ValueError):
    """The saved list cannot be understood: nothing must replace it."""


def _valid(email: object) -> bool:
    return isinstance(email, str) and len(email) <= 200 and bool(_EMAIL.fullmatch(email))


def _read() -> set[str]:
    """The saved list; UnreadableList or OSError when there is one that cannot be read."""
    try:
        listed = json.loads((root_dir() / FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except ValueError:
        raise UnreadableList("unreadable guest list") from None
    if not isinstance(listed, list):
        raise UnreadableList("unreadable guest list")
    return {e for e in listed if _valid(e)}


def list_guests() -> list[str]:
    """The guests; nobody when the list cannot be read."""
    try:
        return sorted(_read())
    except (OSError, ValueError):
        return []


def _save(emails: set[str]) -> None:
    folder = root_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = folder / f"{FILE}.{secrets.token_hex(4)}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(sorted(emails), file)
    os.replace(temporary, folder / FILE)


def add_guest(email: str) -> None:
    email = email.strip().lower()
    if not _valid(email):
        raise ValueError("invalid email address")
    guests = _read() | {email}
    if len(guests) > MAX_GUESTS:
        raise ValueError("too many guests")
    _save(guests)


def remove_guest(email: str) -> None:
    """Close the access. The data folder of the guest is kept."""
    _save(_read() - {email.strip().lower()})
