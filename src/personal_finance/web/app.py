"""Web site. Everything is closed to anyone but the signed-in owner, except the few
public paths below, so that a page added later is protected without doing anything."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from ..store import ENV_DATA_DIR
from . import auth

PUBLIC_PATHS = frozenset(
    {"/healthz", "/signin", "/auth/config", "/auth/login", "/auth/logout"}
)
STATIC_PREFIX = "/static/"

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
    response: Response
    if _from_another_origin(request):
        response = JSONResponse({"detail": "Cross-origin request refused."}, status_code=403)
    elif public or auth.signed_in(request):
        response = await call_next(request)
    elif request.method == "GET" and path == "/":
        response = RedirectResponse("/signin", status_code=303)
    else:
        response = JSONResponse({"detail": "Sign in first."}, status_code=401)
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


def _page(body: str, scripts: str = "") -> str:
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>personal-finance</title>"
        '<link rel="stylesheet" href="/static/site.css">'
        f"<body><h1>personal-finance</h1>{body}{scripts}</body></html>"
    )


@app.get("/signin", response_class=HTMLResponse)
def signin() -> str:
    if not auth.configured():
        return _page("<p>Sign-in is not configured.</p>")
    return _page(
        '<div id="google-button"></div><p id="message" role="alert"></p>',
        '<script src="/static/signin.js" defer></script>',
    )


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return _page(
        "<p>Signed in. The pages are not built yet.</p>"
        '<form method="post" action="/auth/logout"><button>Sign out</button></form>'
    )
