"""Google sign-in for the owner and their guests, and the session cookie that follows it.

The browser gets an ID token from Google; the server verifies it and answers with a
signed cookie holding the email. Only the public OAuth client ID is configured: there is
no client secret. The token must carry the nonce this server gave to this browser, so a
token obtained elsewhere opens no session. The allowed emails are checked at every request,
and each one opens its own data folder only.
Settings are read from the environment at each use; when one is missing, nobody gets in.
"""

from __future__ import annotations

import os
import re
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from google.auth import exceptions
from google.auth.transport import requests
from google.oauth2 import id_token
from itsdangerous import BadSignature, TimestampSigner
from pydantic import BaseModel

from ..store import GUESTS, OWNER_SCOPE, root_dir

# "__Host-": the browser only accepts these cookies over HTTPS, for this exact host.
SESSION_COOKIE = "__Host-session"
NONCE_COOKIE = "__Host-nonce"
SESSION_SECONDS = 7 * 24 * 3600
NONCE_SECONDS = 3600  # time left to sign in once the sign-in page is shown
KEY_FILE = "session.key"

router = APIRouter(prefix="/auth")

# A guest email names a folder: nothing that could leave it.
_EMAIL = re.compile(r"[a-z0-9_%+-]+(\.[a-z0-9_%+-]+)*@[a-z0-9-]+(\.[a-z0-9-]+)+")


class Credential(BaseModel):
    credential: str


def client_id() -> str:
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def allowed_email() -> str:
    return os.environ.get("ALLOWED_EMAIL", "").strip().lower()


def guest_emails() -> set[str]:
    listed = os.environ.get("GUEST_EMAILS", "").lower().split(",")
    return {e for e in (item.strip() for item in listed) if len(e) <= 200 and _EMAIL.fullmatch(e)}


def scope_of(email: str) -> str | None:
    """The data folder an email opens, relative to the data folder; None if not allowed."""
    if email == allowed_email():
        return OWNER_SCOPE
    return f"{GUESTS}/{email}" if email in guest_emails() else None


def configured() -> bool:
    return bool(client_id() and allowed_email())


def _signer(purpose: str) -> TimestampSigner:
    """Sign with a key generated once and kept in the data folder (delete the file to
    close every session). A value signed for one purpose is refused for another."""
    path = root_dir() / KEY_FILE
    if not path.exists():
        temporary = path.with_name(f"{KEY_FILE}.{secrets.token_hex(4)}")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as file:
            file.write(secrets.token_hex(32))
        try:
            os.link(temporary, path)  # never replaces a key written meanwhile
        except FileExistsError:
            pass
        finally:
            temporary.unlink()
    key = path.read_text().strip()
    if not key:
        raise RuntimeError(f"empty session key: delete {KEY_FILE} in the data folder")
    return TimestampSigner(key, salt=purpose)


def _signed(value: str | None, purpose: str, max_age: int) -> str | None:
    """The content of a cookie, if signed by this server and not expired."""
    if not value:
        return None
    try:
        return _signer(purpose).unsign(value, max_age=max_age).decode()
    except BadSignature:
        return None


def _set_cookie(response: Response, name: str, value: str, purpose: str, max_age: int) -> None:
    response.set_cookie(
        name, _signer(purpose).sign(value).decode(), max_age=max_age,
        path="/", secure=True, httponly=True, samesite="lax",
    )


def _delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def session_scope(request: Request) -> str | None:
    """The data folder of a valid session of an account allowed *now*, else None."""
    if not configured():
        return None
    email = _signed(request.cookies.get(SESSION_COOKIE), "session", SESSION_SECONDS)
    return scope_of(email) if email else None


def _verified_email(credential: str, nonce: str) -> str:
    """The email of a Google ID token issued for this site and this nonce."""
    try:
        # Checks the signature, the expiry, the issuer and the audience.
        claims = id_token.verify_oauth2_token(credential, requests.Request(), client_id())
    except exceptions.TransportError as error:
        raise HTTPException(503, "Google est injoignable, réessayez.") from error
    except (ValueError, exceptions.GoogleAuthError) as error:
        raise HTTPException(401, "Connexion Google invalide.") from error
    if claims.get("nonce") != nonce:
        raise HTTPException(401, "Connexion Google invalide.")
    email = str(claims.get("email", "")).lower()
    # Google is authoritative only for Gmail and the domains it hosts ("hd" claim).
    hosted = email.endswith("@gmail.com") or bool(claims.get("hd"))
    if claims.get("email_verified") is not True or not hosted:
        raise HTTPException(403, "Ce compte n’est pas autorisé.")
    return email


@router.get("/config")
def sign_in_config(request: Request, response: Response) -> dict[str, str]:
    if not configured():
        raise HTTPException(503, "La connexion n’est pas configurée.")
    # Kept while valid, so that a second tab does not spoil the first.
    nonce = _signed(request.cookies.get(NONCE_COOKIE), "nonce", NONCE_SECONDS)
    nonce = nonce or secrets.token_urlsafe(24)
    _set_cookie(response, NONCE_COOKIE, nonce, "nonce", NONCE_SECONDS)
    return {"client_id": client_id(), "nonce": nonce}


@router.post("/login", status_code=204)
def login(body: Credential, request: Request, response: Response) -> None:
    if not configured():
        raise HTTPException(503, "La connexion n’est pas configurée.")
    # A form posted by another site cannot send this type without a CORS preflight.
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "Envoyez du JSON.")
    nonce = _signed(request.cookies.get(NONCE_COOKIE), "nonce", NONCE_SECONDS)
    if not nonce:
        raise HTTPException(401, "La page de connexion a expiré, rechargez-la.")
    email = _verified_email(body.credential, nonce)
    if scope_of(email) is None:
        raise HTTPException(403, "Ce compte n’est pas autorisé.")
    _set_cookie(response, SESSION_COOKIE, email, "session", SESSION_SECONDS)
    _delete_cookie(response, NONCE_COOKIE)  # one nonce, one session


@router.post("/logout")
def logout() -> Response:
    response = Response(status_code=303, headers={"Location": "/signin"})
    _delete_cookie(response, SESSION_COOKIE)
    return response
