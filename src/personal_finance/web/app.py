"""Web site (skeleton). Pages, Google sign-in and the dark UI come in later lots."""

from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from ..store import ENV_DATA_DIR

app = FastAPI(title="personal-finance", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/healthz")
def healthz() -> JSONResponse:
    """Liveness probe. Reveals nothing (no version, no path); 503 if the data folder is
    configured but not writable (SQLite needs to write next to its database)."""
    folder = os.environ.get(ENV_DATA_DIR)
    if folder and not (os.path.isdir(folder) and os.access(folder, os.W_OK)):
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok"})


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (
        "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>personal-finance</title>"
        "<body style=\"background:#0f1115;color:#e6e6e6;font-family:system-ui;padding:2rem\">"
        "<h1>personal-finance</h1><p>Site skeleton: nothing to see yet.</p></body></html>"
    )
