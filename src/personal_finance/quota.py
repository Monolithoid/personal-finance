"""How many requests to the AI advisor each guest has left this month, and the little the
owner follows of their use of the site: total of requests and day of the last access.

Kept in a file at the root of the data folder, not in a ledger: restoring a backup must
not give requests back. The owner is not counted.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from datetime import date

from .store import root_dir, write_private

FILE = "quota.json"
DEFAULT_LIMIT = 10
MAX_REQUESTS = 10_000
_lock = threading.Lock()  # one file for everyone: the site runs a single process


class UnreadableQuota(ValueError):
    """The saved counters cannot be understood: nothing must replace them."""


@dataclass(frozen=True)
class Quota:
    limit: int | None  # requests per month; None: no limit
    used: int = 0  # this month
    extra: int = 0  # granted for this month only
    asked: bool = False  # the guest asked the owner for more
    total: int = 0  # answered requests, all months
    seen: str | None = None  # day of the last access, 'YYYY-MM-DD'

    @property
    def remaining(self) -> int | None:
        return None if self.limit is None else max(0, self.limit + self.extra - self.used)


def _month() -> str:
    return date.today().isoformat()[:7]


def _read() -> dict:
    try:
        saved = json.loads((root_dir() / FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        raise UnreadableQuota("unreadable quota file") from None
    if not isinstance(saved, dict) or not all(isinstance(v, dict) for v in saved.values()):
        raise UnreadableQuota("unreadable quota file")
    return saved


def _quota(entry: dict) -> Quota:
    limit = entry.get("limit", DEFAULT_LIMIT)
    # counters saved before the total existed: their last month is all that is known
    kept = {"total": entry.get("total", entry.get("used", 0)), "seen": entry.get("seen")}
    if entry.get("month") != _month():  # a new month: what was used or granted is over
        return Quota(limit, **kept)
    return Quota(limit, entry.get("used", 0), entry.get("extra", 0), entry.get("asked", False), **kept)


def get(email: str) -> Quota:
    """The guest's counters; nothing left when the file cannot be read."""
    try:
        return _quota(_read().get(email, {}))
    except (OSError, UnreadableQuota):
        return Quota(0)


def _change(email: str, **changes) -> None:
    with _lock:
        saved = _read()
        now = _quota(saved.get(email, {}))
        entry = {"month": _month(), **asdict(now)}
        entry.update({name: change(entry[name]) for name, change in changes.items()})
        saved[email] = entry
        write_private(root_dir() / FILE, json.dumps(saved))


def _checked(number: int) -> int:
    if not 0 <= number <= MAX_REQUESTS:
        raise ValueError("invalid number of requests")
    return number


def count(email: str) -> None:
    """One request was answered."""
    _change(email, used=lambda used: used + 1, total=lambda total: total + 1)


def visit(email: str) -> None:
    """Note the day of an access; written once a day."""
    today = date.today().isoformat()
    if get(email).seen != today:
        _change(email, seen=lambda _: today)


def ask_more(email: str) -> None:
    _change(email, asked=lambda _: True)


def grant(email: str, more: int) -> None:
    """Requests added for this month; 0 only closes the guest's demand."""
    _checked(more)
    _change(email, extra=lambda extra: min(extra + more, MAX_REQUESTS), asked=lambda _: False)


def set_limit(email: str, limit: int | None) -> None:
    if limit is not None:
        _checked(limit)
    _change(email, limit=lambda _: limit, asked=lambda _: False)


def forget(email: str) -> None:
    with _lock:
        saved = _read()
        if saved.pop(email, None) is not None:
            write_private(root_dir() / FILE, json.dumps(saved))
