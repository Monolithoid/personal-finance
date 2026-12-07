"""The accounts the owner lets in, besides their own, each with its own data folder.

Kept in a file of its own at the root of the data folder, not in a ledger: restoring a
backup must not let a removed guest back in.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3

from . import quota
from .store import GUESTS, root_dir, write_private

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
    write_private(root_dir() / FILE, json.dumps(sorted(emails)))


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


def has_imported(email: str) -> bool | None:
    """Whether a listed guest has imported a file, without reading anything else of their
    ledger and without creating or changing it; None when it cannot be told."""
    path = root_dir() / GUESTS / email / "finance.sqlite"
    if not path.exists():
        return False
    try:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            return bool(conn.execute("SELECT EXISTS (SELECT 1 FROM imports)").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def delete_account(email: str) -> None:
    """Erase everything a guest has here (ledger, profile, copies, counters), then close
    the access. If erasing fails, the guest stays listed and can try again."""
    if email not in _read():
        raise ValueError("not a guest")  # also keeps the path below to a listed address
    try:
        shutil.rmtree(root_dir() / GUESTS / email)
    except FileNotFoundError:
        pass  # nothing was ever stored
    try:
        quota.forget(email)
    except quota.UnreadableQuota:
        pass  # nothing can be read from it either
    remove_guest(email)
