"""The tutorial every user sees once, laid over the home page after signing in, and can
bring back from the profile page."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import RedirectResponse, Response

from .. import service
from ..store import connect
from . import markdown_lite

router = APIRouter()
REPLAY = "/?tutorial=1"


TEXT = Path(__file__).with_name("tutorial.md")  # the words of the tutorial: edit that file


def overlay(first: bool) -> str:
    """The tutorial as a dialog over the page; it is closed by its button only."""
    close = "J’ai compris, commencer" if first else "Fermer"
    return (
        '<div class="overlay"><div class="dialog" role="dialog" aria-modal="true" aria-labelledby="tutorial-title">'
        f'{markdown_lite.render(TEXT.read_text(encoding="utf-8"))}'
        f'<form method="post" action="/tutorial/done"><button class="primary">{close}</button></form></div></div>'
    )


def wanted(asked: str) -> str:
    """The overlay for a person who never read it, or who asked for it again."""
    with closing(connect()) as conn:
        first = not service.tutorial_done(conn)
    return overlay(first) if first or asked else ""


@router.post("/tutorial/done")
def done() -> Response:
    with closing(connect()) as conn:
        service.finish_tutorial(conn)
    return RedirectResponse("/", status_code=303)
