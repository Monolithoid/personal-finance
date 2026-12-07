"""The owner's page to let guests in or out. It never opens anyone's data."""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import guests, quota
from ..store import is_owner
from . import auth
from .layout import page


def _owner_only() -> None:
    if not is_owner():
        raise HTTPException(403, "Réservé à l’administrateur du site.")


UNREADABLE = ('<p class="alert refused" role="alert">La liste des proches est illisible (guests.json) : '
              "rien n’a été modifié. Corrigez ou supprimez ce fichier sur le serveur.</p>")

router = APIRouter(prefix="/admin", dependencies=[Depends(_owner_only)])


def _guest(email: str) -> str:
    now = quota.get(email)
    hidden = f'<input type="hidden" name="email" value="{escape(email)}">'
    limit = "" if now.limit is None else str(now.limit)
    used = f"{now.used} demande(s) ce mois-ci" + (
        ", sans limite" if now.limit is None else
        f", reste {now.remaining} sur {now.limit + now.extra}" + (f" (dont {now.extra} ajoutées)" if now.extra else ""))
    asked = ""
    if now.asked:
        asked = (f'<form class="filters" method="post" action="/admin/grant">{hidden}<input type="hidden" name="more" value="0">'
                 '<strong class="alert">Demande plus de demandes</strong><button>Ignorer</button></form>')
    return (
        f'<section class="panel stack"><h2>{escape(email)}</h2><p>Conseiller IA : {used}.</p>{asked}'
        f'<form class="filters" method="post" action="/admin/grant">{hidden}<label>Ajouter pour ce mois '
        f'<input type="number" name="more" min="1" max="{quota.MAX_REQUESTS}" required></label><button>Ajouter</button></form>'
        f'<form class="filters" method="post" action="/admin/limit">{hidden}<label>Limite par mois (vide : aucune) '
        f'<input type="number" name="limit" min="0" max="{quota.MAX_REQUESTS}" value="{limit}"></label>'
        "<button>Enregistrer la limite</button></form>"
        f'<form method="post" action="/admin/remove">{hidden}<button>Retirer l’accès</button></form></section>'
    )


def _page(notice: str = "", status: int = 200) -> HTMLResponse:
    people = "".join(_guest(email) for email in guests.list_guests())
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
