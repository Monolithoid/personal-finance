"""Web site. Everything is closed to anyone but the signed-in owner and guests, except the
few public paths below, so that a page added later is protected without doing anything.
Each request only sees the data folder of the person who sent it."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import quota
from ..store import ENV_DATA_DIR, NOBODY, guest_email, scoped
from . import accounts_page, admin_page, advice_page, auth, budget_page, checks_page, data_page, history_page, pages, settings_page, support_page, tutorial_page
from .layout import frame

PUBLIC_PATHS = frozenset(
    {"/healthz", "/signin", "/auth/config", "/auth/login", "/auth/logout"}
)
STATIC_PREFIX = "/static/"
PAGES = frozenset({"/", "/data", "/backup", "/advice", "/support", "/budget", "/checks", "/transactions", "/proposals", "/import", "/profile", "/settings", "/history", "/admin"})  # visitors are sent to sign in
# The file limit plus room for the multipart envelope and the other fields.
MAX_BODY_BYTES = pages.MAX_FILE_BYTES + 64 * 1024

# What the Google sign-in button needs, and nothing else from outside.
CSP = (
    "default-src 'self'; "
    "script-src 'self' https://accounts.google.com/gsi/client; "
    "style-src 'self' https://accounts.google.com/gsi/style; "
    "frame-src https://accounts.google.com/gsi/; "
    "connect-src 'self' https://accounts.google.com/gsi/; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "Cross-Origin-Opener-Policy": "same-origin-allow-popups",  # the Google popup answers us
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}

app = FastAPI(title="personal-finance", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(auth.router)
app.include_router(accounts_page.router)
app.include_router(pages.router)
app.include_router(budget_page.router)
app.include_router(checks_page.router)
app.include_router(advice_page.router)
app.include_router(support_page.router)
app.include_router(data_page.router)
app.include_router(settings_page.router)
app.include_router(history_page.router)
app.include_router(tutorial_page.router)
app.include_router(admin_page.router)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


def _from_another_origin(request: Request) -> bool:
    """True for a write sent by a page of another origin. SameSite cookies alone do not
    stop a sibling subdomain. Browsers set these headers; scripts cannot forge them."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return False  # these must never change anything
    site = request.headers.get("sec-fetch-site")
    if site:
        return site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    return bool(origin) and urlsplit(origin).netloc != request.headers.get("host")


def _too_large(request: Request) -> bool:
    """Refused before anything is read: an upload is spooled to disk while it arrives.
    A body must announce its size (the server then enforces it)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return False
    if "transfer-encoding" in request.headers:
        return True
    length = request.headers.get("content-length", "0")
    limit = MAX_BODY_BYTES
    if request.scope["path"] == data_page.RESTORE_PATH:
        limit = data_page.MAX_BACKUP_BYTES + 64 * 1024
    return not length.isdecimal() or int(length) > limit


def _note_visit() -> None:
    email = guest_email()
    if email:
        try:
            quota.visit(email)
        except (OSError, quota.UnreadableQuota):
            pass  # following the use of the site must never close it


class NoWebSocket:
    """The gate below only sees HTTP: refuse WebSockets until one is gated too."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await self.app(scope, receive, send)


app.add_middleware(NoWebSocket)


@app.middleware("http")
async def gate(request: Request, call_next):
    path = request.scope["path"]
    public = path in PUBLIC_PATHS or path.startswith(STATIC_PREFIX)
    scope = None if public else auth.session_scope(request)
    response: Response
    if _from_another_origin(request):
        response = JSONResponse({"detail": "Requête d’une autre origine refusée."}, status_code=403)
    elif not (public or scope) and request.method == "GET" and path in PAGES:
        response = RedirectResponse("/signin", status_code=303)
    elif not (public or scope):
        response = JSONResponse({"detail": "Connectez-vous d’abord."}, status_code=401)
    elif _too_large(request):
        response = JSONResponse({"detail": "Requête trop volumineuse ou de taille inconnue."}, status_code=413)
    else:
        with scoped(scope or NOBODY):
            _note_visit()
            response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if not path.startswith(STATIC_PREFIX):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/healthz")
def healthz() -> JSONResponse:
    """Liveness probe. Reveals nothing (no version, no path); 503 if the data folder is
    configured but not writable (SQLite needs to write next to its database)."""
    folder = os.environ.get(ENV_DATA_DIR)
    if folder and not (os.path.isdir(folder) and os.access(folder, os.W_OK)):
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok"})


@app.get("/signin", response_class=HTMLResponse)
def signin(deleted: str = "") -> str:
    title = "<h1>personal-finance</h1>"
    if deleted:
        title += '<p class="notice" role="status">Votre compte et vos données ont été supprimés de ce site.</p>'
    if not auth.configured():
        return frame(title + "<p>La connexion n’est pas configurée.</p>")
    return frame(
        title + '<div id="google-button"></div><p id="message" role="alert"></p>'
        '<script src="/static/signin.js" defer></script>'
    )
