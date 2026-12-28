"""The HTML frame shared by every page. `body` and `scripts` are trusted markup."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from html import escape
from pathlib import Path

from .. import checks, guests, quota
from ..store import connect, is_owner

# Changes with any static file: a browser must not dress a new page in an old stylesheet.
VERSION = hashlib.sha256(
    b"".join(p.read_bytes() for p in sorted((Path(__file__).parent / "static").iterdir()))
).hexdigest()[:12]
_STATIC = re.compile(r'(href|src)="(/static/[\w.-]+)"')  # escaped text of the ledger cannot match


def _versioned(markup: str) -> str:
    return _STATIC.sub(rf'\1="\2?v={VERSION}"', markup)


LINKS = (("/", "Accueil"), ("/transactions", "Opérations"), ("/budget", "À venir"), ("/history", "Évolution"),
         ("/advice", "Conseils"), ("/checks", "Vérifications"), ("/support", "Impôts"), ("/settings", "Réglages"))
STRIPE = '<div class="stripe" aria-hidden="true">' + "<span></span>" * 7 + "</div>"


def _to_check() -> int:
    """Movements still to look at, told on their tab."""
    try:
        with closing(connect()) as conn:
            return sum(f.verdict != checks.NORMAL for f in checks.findings(conn))
    except (OSError, sqlite3.Error):
        return 0  # a tab must not break a page


def _nav(current: str) -> str:
    mark = ' aria-current="page"'
    count = _to_check()
    shown = tuple((path, f"{name} ({count})" if count and path == "/checks" else name) for path, name in LINKS)
    if is_owner():
        waiting = sum(quota.get(email).asked for email in guests.list_guests())
        shown += (("/admin", f"Administration ({waiting})" if waiting else "Administration"),)
    links = "".join(
        f'<a href="{path}"{mark if path == current else ""}>{name}</a>' for path, name in shown
    )
    return (
        '<header><a class="brand" href="/"><img src="/static/favicon.svg" alt="personal-finance" width="44" height="44"></a>'
        f'<nav>{links}</nav>'
        '<form method="post" action="/auth/logout"><button>Se déconnecter</button></form></header>'
    )


def frame(content: str, title: str = "personal-finance") -> str:
    return _versioned(
        '<!doctype html><html lang="fr"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title>"
        '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">'
        '<link rel="manifest" href="/static/app.webmanifest">'  # lets the site be installed as an app
        '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">'
        '<meta name="theme-color" content="#0f1116">'
        '<link rel="stylesheet" href="/static/site.css">'
        f'<body>{STRIPE}<div class="wrap">{content}</div></body></html>'
    )


def page(title: str, body: str, current: str) -> str:
    """A page of the signed-in owner, with the navigation."""
    return frame(f"{_nav(current)}<main><h1>{escape(title)}</h1>{body}</main>", f"{title} · personal-finance")
