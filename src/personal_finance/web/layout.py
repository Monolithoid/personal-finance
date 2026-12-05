"""The HTML frame shared by every page. `body` and `scripts` are trusted markup."""

from __future__ import annotations

from html import escape

LINKS = (("/", "Comptes"), ("/transactions", "Opérations"), ("/budget", "Budget"), ("/advice", "Conseils"), ("/checks", "Vérifications"), ("/import", "Import"), ("/backup", "Sauvegarde"), ("/profile", "Mon profil"))
STRIPE = '<div class="stripe" aria-hidden="true">' + "<span></span>" * 7 + "</div>"


def _nav(current: str) -> str:
    mark = ' aria-current="page"'
    links = "".join(
        f'<a href="{path}"{mark if path == current else ""}>{name}</a>' for path, name in LINKS
    )
    return (
        '<header><a class="brand" href="/"><img src="/static/favicon.svg" alt="personal-finance" width="44" height="44"></a>'
        f'<nav>{links}</nav>'
        '<form method="post" action="/auth/logout"><button>Se déconnecter</button></form></header>'
    )


def frame(content: str, title: str = "personal-finance") -> str:
    return (
        '<!doctype html><html lang="fr"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title>"
        '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">'
        '<link rel="stylesheet" href="/static/site.css">'
        f'<body>{STRIPE}<div class="wrap">{content}</div></body></html>'
    )


def page(title: str, body: str, current: str) -> str:
    """A page of the signed-in owner, with the navigation."""
    return frame(f"{_nav(current)}<main><h1>{escape(title)}</h1>{body}</main>", f"{title} · personal-finance")
