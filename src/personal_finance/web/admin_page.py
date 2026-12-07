"""The owner's page to let guests in or out. It never opens anyone's data."""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import guests
from ..store import is_owner
from . import auth
from .layout import page


def _owner_only() -> None:
    if not is_owner():
        raise HTTPException(403, "Réservé à l’administrateur du site.")


UNREADABLE = ('<p class="alert refused" role="alert">La liste des proches est illisible (guests.json) : '
              "rien n’a été modifié. Corrigez ou supprimez ce fichier sur le serveur.</p>")

router = APIRouter(prefix="/admin", dependencies=[Depends(_owner_only)])


def _page(notice: str = "", status: int = 200) -> HTMLResponse:
    rows = "".join(
        f'<form class="filters" method="post" action="/admin/remove"><span>{escape(email)}</span>'
        f'<input type="hidden" name="email" value="{escape(email)}"><button>Retirer</button></form>'
        for email in guests.list_guests()
    )
    body = (
        f"{notice}"
        '<form class="panel stack" method="post" action="/admin/add"><h2>Inviter un proche</h2>'
        '<label>Adresse Google (Gmail ou Workspace) <input type="email" name="email" maxlength="200" required></label>'
        '<p class="muted">La personne se connecte sur ce site avec ce compte. Aucun message ne lui est envoyé.</p>'
        '<button class="primary">Ajouter</button></form>'
        f'<section class="panel stack"><h2>Proches autorisés</h2>{rows or "<p>Personne pour l’instant.</p>"}'
        '<p class="muted">Retirer une adresse ferme l’accès tout de suite. Ses données restent sur le serveur '
        "et reviennent si vous l’ajoutez de nouveau.</p></section>"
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
