"""What the pages need to call the AI advisor within the quota of each person."""

from __future__ import annotations

from .. import llm, quota
from ..store import guest_email
from .running import PersonalLock

# One request at a time per person, all pages together: the quota cannot be overrun.
RUNNING = PersonalLock()

EXHAUSTED = ('Vos demandes au Conseiller IA sont épuisées pour ce mois-ci. '
             '<a href="/settings#advisor">En demander plus</a>.')


class Metered:
    """The provider's client; the first answer it gets counts as one request."""

    def __init__(self) -> None:
        self._client = llm.OpenAI()
        self._counted = False

    def ask(self, *args):
        answer = self._client.ask(*args)
        email = guest_email()
        if email and not self._counted:
            quota.count(email)
            self._counted = True
        return answer

    def __getattr__(self, name: str):
        return getattr(self._client, name)


def left() -> int | None:
    """Requests left to the person being served; None when there is no limit."""
    email = guest_email()
    return quota.get(email).remaining if email else None


def exhausted() -> bool:
    return left() == 0


def disabled() -> str:
    """Attribute of a button that would ask the AI advisor."""
    return " disabled" if exhausted() else ""


def reminder() -> str:
    """Shown beside such a button."""
    number = left()
    if number is None:
        return ""
    if number == 0:
        return f'<p class="alert">{EXHAUSTED}</p>'
    plural = "s" if number > 1 else ""
    return (f'<p class="muted">Il vous reste {number} demande{plural} au Conseiller IA ce mois-ci. '
            '<a href="/settings#advisor">En demander plus</a>.</p>')
