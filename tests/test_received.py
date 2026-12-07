"""Child support paid to the person signed in."""

import json

import pytest
from fastapi.testclient import TestClient

from personal_finance import llm, support
from personal_finance.store import connect
from personal_finance.web import auth
from personal_finance.web.app import app

import synth

OWNER = "owner@gmail.com"
OPERATIONS = [
    ("20250105", "150.00", "R1", "VIR PARENT EXEMPLE PENSION JANVIER"),
    ("20250205", "150.00", "R2", "VIR PARENT EXEMPLE PENSION FEVRIER"),
    ("20250210", "40.00", "R3", "VIR AMI EXEMPLE REPAS"),
    ("20250212", "-20.00", "R4", "VIR PENSION DU CHAT"),
]


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", OWNER)
    c = TestClient(app, base_url="https://testserver", follow_redirects=False)
    c.cookies.set(auth.SESSION_COOKIE, auth._signer("session").sign(OWNER).decode())
    c.post("/import", files={"file": ("x.ofx", synth.ofx(OPERATIONS).encode("cp1252"))})
    return c


def ids():
    return {r["fitid"]: r["id"] for r in connect().execute("SELECT id, fitid FROM transactions")}


def decide(client, tx, do="keep"):
    return client.post("/support/received", data={"tx": tx, "do": do, "year": "2025"})


def test_credits_are_suggested_kept_and_added_up(client):
    conn = connect()
    assert [r["amount_cents"] for r in support.received_candidates(conn, 2025)] == [15000, 15000]
    assert len(support.received_candidates(conn, 2025, "repas")) == 1
    first, second = ids()["R1"], ids()["R2"]
    assert decide(client, first).status_code == 303
    assert decide(client, second).status_code == 303
    shown = client.get("/support?year=2025").text
    assert "1AO" in shown and "300,00" in shown
    assert "300,00" in client.get("/support/export.csv?year=2025").text
    assert decide(client, first, "drop").status_code == 303
    assert [r["id"] for r in support.received(connect(), 2025)] == [second]


def test_a_debit_or_an_unknown_operation_is_not_support_received(client):
    assert decide(client, ids()["R4"]).status_code == 400
    assert decide(client, 999999).status_code == 400
    assert support.received(connect(), 2025) == []


def test_the_advisor_proposes_and_nothing_counts_until_kept(client, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "invented")
    sent = {}

    def ask(self, system, user, name, schema):
        sent[name] = user
        if name != "received":
            return {key: ("" if rule.get("type") == "string" else []) for key, rule in schema["properties"].items()}
        found = [{"id": o["id"], "reason": "même expéditeur"} for o in json.loads(user)["operations"] if "PENSION" in o["label"]]
        return {"proposals": found + found + [{"id": 99, "reason": "inconnue"}]}

    monkeypatch.setattr(llm.OpenAI, "ask", ask)
    assert "2 opération(s)" in client.post("/support/ask", data={"year": "2025"}).text
    assert "CHAT" not in sent["received"]  # a debit is not sent
    assert support.received(connect(), 2025) == []
    proposed = [r["id"] for r in support.received(connect(), 2025, support.PROPOSED)]
    assert len(proposed) == 2
    assert "même expéditeur" in client.get("/support?year=2025").text
    decide(client, proposed[0])
    decide(client, proposed[1], "reject")
    client.post("/support/ask", data={"year": "2025"})
    assert [r["id"] for r in support.received(connect(), 2025)] == [proposed[0]]
    assert support.received(connect(), 2025, support.PROPOSED) == []  # dismissed: not proposed again
    assert [r["id"] for r in support.received_candidates(connect(), 2025, "FEVRIER")] == [proposed[1]]
