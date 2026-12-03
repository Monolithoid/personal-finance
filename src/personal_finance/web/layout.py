"""The HTML frame shared by every page. `body` and `scripts` are trusted markup."""

from __future__ import annotations

from html import escape

NAV = (
    '<nav><a href="/">Accounts</a><a href="/transactions">Transactions</a><a href="/import">Import</a>'
    '<form method="post" action="/auth/logout"><button>Sign out</button></form></nav>'
)


def frame(content: str, title: str = "personal-finance") -> str:
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title>"
        '<link rel="stylesheet" href="/static/site.css">'
        f"<body>{content}</body></html>"
    )


def page(title: str, body: str) -> str:
    """A page of the signed-in owner, with the navigation."""
    return frame(f"{NAV}<h1>{escape(title)}</h1>{body}", f"{title} · personal-finance")
