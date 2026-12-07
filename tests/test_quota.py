"""Guests have a monthly number of requests to the AI advisor; the owner has no limit."""

import json

import pytest
from fastapi.testclient import TestClient

from personal_finance import guests, llm, quota
from personal_finance.web import auth
from personal_finance.web.app import app

import synth

OWNER, GUEST = "owner@gmail.com", "guest@gmail.com"
BUTTONS = {"/advice/ask": "/advice", "/checks/analyse": "/checks", "/support/ask": "/support",
           "/proposals/run": "/transactions"}


@pytest.fixture(autouse=True)
def data(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", OWNER)
    monkeypatch.setenv("LLM_API_KEY", "invented")
    guests.add_guest(GUEST)
    return tmp_path


@pytest.fixture
def answers(monkeypatch):
    """Stands for the provider: every call is answered with something usable."""
    calls = []

    def ask(self, system, user, name, schema):
        calls.append(name)
        return {key: ("ok" if rule.get("type") == "string" else []) for key, rule in schema["properties"].items()}

    monkeypatch.setattr(llm.OpenAI, "ask", ask)
    return calls


def client(email):
    c = TestClient(app, base_url="https://testserver", follow_redirects=False)
    c.cookies.set(auth.SESSION_COOKIE, auth._signer("session").sign(email).decode())
    return c


def upload(c):
    c.post("/import", files={"file": ("x.ofx", synth.ofx(synth.CHECKING_OFX).encode("cp1252"))})


def test_an_answered_request_counts_for_a_guest_only(answers):
    for email in (GUEST, OWNER):
        c = client(email)
        upload(c)
        assert c.post("/advice/ask").status_code == 200
    assert quota.get(GUEST).remaining == quota.DEFAULT_LIMIT - 1
    assert quota.get(OWNER).used == 0


def test_a_failed_request_does_not_count(monkeypatch):
    def ask(self, *args):
        raise llm.LLMError("down")

    monkeypatch.setattr(llm.OpenAI, "ask", ask)
    guest = client(GUEST)
    upload(guest)
    assert guest.post("/advice/ask").status_code == 502
    assert quota.get(GUEST).used == 0


@pytest.mark.parametrize("action", BUTTONS)
def test_nothing_is_asked_once_the_limit_is_reached(answers, action):
    quota.set_limit(GUEST, 0)
    guest = client(GUEST)
    upload(guest)
    shown = guest.get(BUTTONS[action]).text
    assert " disabled>" in shown and 'href="/profile#advisor"' in shown
    data = {"categories": "(none)"} if action == "/proposals/run" else {}
    assert guest.post(action, data=data).status_code == 429
    assert not answers


def test_the_guest_asks_and_the_owner_grants():
    quota.set_limit(GUEST, 0)
    guest, owner = client(GUEST), client(OWNER)
    assert guest.post("/profile/more").status_code == 303
    assert "transmise" in guest.get("/profile").text
    assert "Administration (1)" in owner.get("/").text
    assert owner.post("/admin/grant", data={"email": GUEST, "more": "30"}).status_code == 303
    assert quota.get(GUEST).remaining == 30 and not quota.get(GUEST).asked
    assert "Administration (1)" not in owner.get("/").text
    assert owner.post("/admin/limit", data={"email": GUEST, "limit": ""}).status_code == 303
    assert quota.get(GUEST).remaining is None


def test_a_guest_cannot_change_a_quota():
    guest = client(GUEST)
    assert guest.post("/admin/grant", data={"email": GUEST, "more": "99"}).status_code == 403
    assert guest.post("/admin/limit", data={"email": GUEST, "limit": ""}).status_code == 403
    assert quota.get(GUEST).remaining == quota.DEFAULT_LIMIT


@pytest.mark.parametrize("fields", [{"email": GUEST, "more": "-1"}, {"email": GUEST, "more": "x"},
                                    {"email": GUEST, "more": "999999"}, {"email": "who@gmail.com", "more": "1"}])
def test_bad_grants_are_refused(fields):
    assert client(OWNER).post("/admin/grant", data=fields).status_code == 400


def test_a_new_month_starts_over_and_keeps_the_limit(data):
    old = {"limit": 3, "month": "2000-01", "used": 3, "extra": 5, "asked": True}
    (data / "quota.json").write_text(json.dumps({GUEST: old}))
    assert quota.get(GUEST) == quota.Quota(3, total=3)


def test_unreadable_counters_give_nothing_and_are_kept(data):
    (data / "quota.json").write_text("broken")
    assert quota.get(GUEST).remaining == 0
    r = client(OWNER).post("/admin/grant", data={"email": GUEST, "more": "1"})
    assert r.status_code == 500 and (data / "quota.json").read_text() == "broken"


def test_guests_are_told_about_privacy_on_import_and_profile():
    for path in ("/import", "/profile"):
        assert "s’engage à ne pas le faire" in client(GUEST).get(path).text
        assert "s’engage" not in client(OWNER).get(path).text
