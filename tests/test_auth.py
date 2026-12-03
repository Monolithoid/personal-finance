import pytest
from fastapi.testclient import TestClient
from google.auth import exceptions
from starlette.websockets import WebSocketDisconnect

from personal_finance.web import auth
from personal_finance.web.app import app

OWNER = "owner@gmail.com"


@pytest.fixture(autouse=True)
def settings(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", " Owner@gmail.com ")

    def verify(credential, request, audience):
        """Stands for Google: the credential is "email nonce", or names a failure."""
        assert audience == "client-id"
        if credential == "forged":
            raise ValueError("bad signature")
        if credential == "offline":
            raise exceptions.TransportError("no network")
        email, _, nonce = credential.partition(" ")
        return {"email": email, "nonce": nonce,
                "email_verified": not email.startswith("unverified")}

    monkeypatch.setattr(auth.id_token, "verify_oauth2_token", verify)


def browser() -> TestClient:
    # HTTPS, so that the secure cookies are sent back.
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def sign_in(client, email):
    """What the page does: gets a nonce, then sends a token carrying it."""
    nonce = client.get("/auth/config").json()["nonce"]
    credential = email if email in ("forged", "offline") else f"{email} {nonce}"
    return client.post("/auth/login", json={"credential": credential})


def owner() -> TestClient:
    client = browser()
    assert sign_in(client, OWNER).status_code == 204
    return client


def test_visitor_is_kept_out():
    client = browser()
    response = client.get("/")
    assert response.status_code == 303 and response.headers["location"] == "/signin"
    # A path nobody declared public is closed, even before it exists.
    assert client.get("/not-a-page-yet").status_code == 401
    assert client.post("/").status_code == 401
    assert client.get("/static/../not-a-page-yet").status_code == 401


def test_public_pages_and_headers(tmp_path):
    client = browser()
    for path in ("/signin", "/static/signin.js", "/static/site.css", "/healthz"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert client.get("/signin").headers["cache-control"] == "no-store"
    assert OWNER not in client.get("/signin").text


def test_owner_signs_in_then_out(tmp_path):
    client = browser()
    response = sign_in(client, "OWNER@gmail.com")
    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("__host-session", "httponly", "secure", "samesite=lax"))
    assert auth.NONCE_COOKIE not in client.cookies
    assert client.get("/").status_code == 200
    assert (tmp_path / "session.key").stat().st_mode & 0o777 == 0o600

    out = client.post("/auth/logout")
    assert out.status_code == 303 and out.headers["location"] == "/signin"
    assert client.get("/").status_code == 303


@pytest.mark.parametrize(("credential", "status"), [
    ("other@gmail.com", 403), ("forged", 401), ("offline", 503), ("unverified@gmail.com", 403),
])
def test_refused_sign_in(credential, status):
    client = browser()
    assert sign_in(client, credential).status_code == status
    assert auth.SESSION_COOKIE not in client.cookies


def test_address_google_does_not_vouch_for_is_refused(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAIL", "owner@example.com")
    assert sign_in(browser(), "owner@example.com").status_code == 403


def test_token_of_another_browser_is_refused():
    victim, thief = browser(), browser()
    token = {"credential": f"{OWNER} {victim.get('/auth/config').json()['nonce']}"}
    assert thief.post("/auth/login", json=token).status_code == 401
    thief.get("/auth/config")
    assert thief.post("/auth/login", json=token).status_code == 401


def test_form_post_is_refused():
    client = browser()
    nonce = client.get("/auth/config").json()["nonce"]
    response = client.post("/auth/login", content=f'{{"credential": "{OWNER} {nonce}"}}',
                           headers={"content-type": "text/plain"})
    assert response.status_code in (415, 422)
    assert auth.SESSION_COOKIE not in client.cookies


@pytest.mark.parametrize("name", ["NONCE_SECONDS", "SESSION_SECONDS"])
def test_expiry(monkeypatch, name):
    client = browser()
    if name == "SESSION_SECONDS":
        client = owner()
    nonce = client.get("/auth/config").json()["nonce"]
    monkeypatch.setattr(auth, name, -1)
    if name == "SESSION_SECONDS":
        assert client.get("/").status_code == 303
    else:
        body = {"credential": f"{OWNER} {nonce}"}
        assert client.post("/auth/login", json=body).status_code == 401


@pytest.mark.parametrize("value", [OWNER, f"{OWNER}.AAAAAA.forged"])
def test_unsigned_session_is_refused(value):
    client = browser()
    client.cookies.set(auth.SESSION_COOKIE, value)
    assert client.get("/").status_code == 303


def test_nonce_cookie_is_no_session():
    client = browser()
    client.get("/auth/config")
    client.cookies.set(auth.SESSION_COOKIE, client.cookies[auth.NONCE_COOKIE])
    assert client.get("/").status_code == 303


def test_changing_the_allowed_email_closes_the_session(monkeypatch):
    client = owner()
    monkeypatch.setenv("ALLOWED_EMAIL", "someone-else@gmail.com")
    assert client.get("/").status_code == 303


@pytest.mark.parametrize("variable", ["GOOGLE_CLIENT_ID", "ALLOWED_EMAIL"])
def test_unconfigured_site_lets_nobody_in(monkeypatch, variable):
    client = owner()
    monkeypatch.delenv(variable)
    assert client.get("/").status_code == 303
    assert client.get("/auth/config").status_code == 503
    assert client.post("/auth/login", json={"credential": "x"}).status_code == 503
    assert "n’est pas configurée" in client.get("/signin").text


@pytest.mark.parametrize("headers", [
    {"sec-fetch-site": "cross-site"},
    {"sec-fetch-site": "same-site"},  # a sibling subdomain
    {"origin": "https://other.testserver"},
    {"origin": "null"},
])
def test_write_from_another_origin_is_refused(headers):
    client = owner()
    assert client.post("/auth/logout", headers=headers).status_code == 403
    assert client.get("/").status_code == 200


@pytest.mark.parametrize("headers", [
    {"sec-fetch-site": "same-origin"}, {"origin": "https://testserver"},
])
def test_write_from_the_site_is_accepted(headers):
    assert owner().post("/auth/logout", headers=headers).status_code == 303


def test_websockets_are_refused():
    with pytest.raises(WebSocketDisconnect):
        with owner().websocket_connect("/live"):
            pass
