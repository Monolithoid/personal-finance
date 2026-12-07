"""The owner's page to let guests in or out and follow their use of the site. Of their
data, it only asks whether a file was imported."""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import guests, quota
from ..store import is_owner
from . import auth
from .french import day
from .layout import page


def _owner_only() -> None:
    if not is_owner():
        raise HTTPException(403, "Réservé à l’administrateur du site.")


UNREADABLE = ('<p class="alert refused" role="alert">La liste des proches est illisible (guests.json) : '
              "rien n’a été modifié. Corrigez ou supprimez ce fichier sur le serveur.</p>")

router = APIRouter(prefix="/admin", dependencies=[Depends(_owner_only)])


IMPORTED = {True: "Oui", False: "Non", None: "?"}
COLUMNS = ("<th>Utilisateur</th><th>Dernier accès</th><th class=\"amount\">IA ce mois</th>"
           "<th class=\"amount\">IA au total</th><th>Importation</th><th>Gestion</th>")


def _row(email: str) -> str:
    now = quota.get(email)
    hidden = f'<input type="hidden" name="email" value="{escape(email)}">'
    limit = "" if now.limit is None else str(now.limit)
    month = str(now.used) if now.limit is None else f"{now.used} / {now.limit + now.extra}"
    asked = ""
    if now.asked:
        asked = (f'<form class="filters" method="post" action="/admin/grant">{hidden}<input type="hidden" name="more" value="0">'
                 '<strong class="alert">Demande plus de demandes</strong><button>Ignorer</button></form>')
    return (
        f"<tr><th scope=\"row\">{escape(email)}{asked}</th>"
        f'<td class="nowrap">{day(now.seen) if now.seen else "—"}</td>'
        f'<td class="amount">{month}</td><td class="amount">{now.total}</td>'
        f"<td>{IMPORTED[guests.has_imported(email)]}</td>"
        f'<td><details{" open" if now.asked else ""}><summary>Gérer</summary>'
        f'<form class="filters" method="post" action="/admin/grant">{hidden}<label>Ajouter pour ce mois '
        f'<input type="number" name="more" min="1" max="{quota.MAX_REQUESTS}" required></label><button>Ajouter</button></form>'
        f'<form class="filters" method="post" action="/admin/limit">{hidden}<label>Limite par mois (vide : aucune) '
        f'<input type="number" name="limit" min="0" max="{quota.MAX_REQUESTS}" value="{limit}"></label>'
        "<button>Enregistrer la limite</button></form>"
        f'<form method="post" action="/admin/remove">{hidden}<button>Retirer l’accès</button></form></details></td></tr>'
    )


def _page(notice: str = "", status: int = 200) -> HTMLResponse:
    people = "".join(_row(email) for email in guests.list_guests())
    if people:
        people = (f'<section class="panel"><div class="scroll"><table><thead><tr>{COLUMNS}</tr></thead>'
                  f"<tbody>{people}</tbody></table></div></section>")
    body = (
        f"{notice}"
        '<form class="panel stack" method="post" action="/admin/add"><h2>Inviter un proche</h2>'
        '<label>Adresse Google (Gmail ou Workspace) <input type="email" name="email" maxlength="200" required></label>'
        '<p class="muted">La personne se connecte sur ce site avec ce compte. Aucun message ne lui est envoyé. '
        f"Elle a {quota.DEFAULT_LIMIT} demandes au Conseiller IA par mois, à ajuster ensuite.</p>"
        '<button class="primary">Ajouter</button></form>'
        f'{people or "<p>Aucun proche pour l’instant.</p>"}'
        '<p class="muted">Retirer l’accès prend effet tout de suite. Les données restent sur le serveur '
        "et reviennent si vous ajoutez de nouveau l’adresse.</p>"
    )
    return HTMLResponse(page("Administration", body, "/admin"), status_code=status)


@router.get("", response_class=HTMLResponse)
def show() -> HTMLResponse:
    return _page()


@router.post("/add")
def add(email: str = Form("")) -> Response:
    if email.strip().lower() == auth.allowed_email():
        return _page('<p class="alert refused" role="alert">C’est votre propre adresse.</p>', 400)
    try:
        guests.add_guest(email)
    except guests.UnreadableList:
        return _page(UNREADABLE, 500)
    except ValueError:
        return _page('<p class="alert refused" role="alert">Adresse non ajoutée : adresse illisible, '
                     f"ou déjà {guests.MAX_GUESTS} proches.</p>", 400)
    return RedirectResponse("/admin", status_code=303)


@router.post("/remove")
def remove(email: str = Form("")) -> Response:
    try:
        guests.remove_guest(email)
    except guests.UnreadableList:
        return _page(UNREADABLE, 500)
    return RedirectResponse("/admin", status_code=303)


def _count(text: str) -> int:
    if not (text.isdecimal() and len(text) < 9):
        raise ValueError("not a number")
    return int(text)


def _set(email: str, change) -> Response:
    """Change the quota of a listed guest, and only of one."""
    if email not in guests.list_guests():
        return _page('<p class="alert refused" role="alert">Adresse inconnue.</p>', 400)
    try:
        change()
    except quota.UnreadableQuota:
        return _page('<p class="alert refused" role="alert">Les compteurs sont illisibles (quota.json) : '
                     "rien n’a été modifié. Corrigez ou supprimez ce fichier sur le serveur.</p>", 500)
    except ValueError:
        return _page('<p class="alert refused" role="alert">Nombre non valable.</p>', 400)
    return RedirectResponse("/admin", status_code=303)


@router.post("/grant")
def grant(email: str = Form(""), more: str = Form("")) -> Response:
    return _set(email, lambda: quota.grant(email, _count(more.strip())))


@router.post("/limit")
def limit(email: str = Form(""), limit: str = Form("")) -> Response:
    return _set(email, lambda: quota.set_limit(email, _count(limit.strip()) if limit.strip() else None))
