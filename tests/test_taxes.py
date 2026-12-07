import json

from personal_finance import llm, support, taxes
from personal_finance.store import connect

from test_budget import load, row
from test_pages import client, data  # noqa: F401 - fixtures

LEDGER = [  # newest first, invented
    row("07/04/2026", "DON ASSOCIATION EXEMPLE", "-30,00"),
    row("06/03/2026", "VIR VERS A EXEMPLE", "-100,00"),
    row("07/02/2026", "DON ASSOCIATION EXEMPLE", "-20,00"),
    row("07/02/2025", "DON ASSOCIATION EXEMPLE", "-10,00"),
]


class Fake:
    """Files under `kind` every group whose label holds `word`."""

    def __init__(self, word="DON", kind="donation", extra=()):
        self.word, self.kind, self.extra = word, kind, list(extra)

    def ask(self, system, user, name, schema):
        self.sent = json.loads(user)
        found = [o["id"] for o in self.sent["operations"] if self.word in o["label"]]
        return {"summary": "Un don repéré.", "leads": [
            {"kind": self.kind, "operations": [*found, 99], "reason": "reçu à garder"}, *self.extra]}


def test_the_llm_points_and_only_what_is_kept_is_added_up(conn, tmp_path):
    load(conn, tmp_path, LEDGER)
    fake = Fake(extra=[{"kind": "invented", "operations": [0], "reason": "x"},
                       {"kind": "schooling", "operations": [0], "reason": "au lycée ?"}])
    assert taxes.ask(conn, fake, 2026) == 2
    assert [(o["count"], o["total"]) for o in fake.sent["operations"]] == [(1, -100.0), (2, -50.0)]
    donation, schooling = taxes.leads(conn, 2026)
    assert donation.total_cents == 0 and len(donation.proposed) == 2 and taxes.summary(conn, 2026) == "Un don repéré."
    assert schooling.kind == "schooling" and not schooling.proposed  # a number of children, no amount
    first, second = (o.transaction_id for o in donation.proposed)
    assert taxes.decide(conn, [first], [second]) == 2 and taxes.decide(conn, [first], []) == 0
    assert taxes.leads(conn, 2026)[0].total_cents == 2000 and taxes.leads(conn, 2025) == []
    assert taxes.ask(conn, Fake(), 2026) == 0  # decided ones are not proposed again
    taxes.release(conn, first)
    assert taxes.ask(conn, Fake(), 2026) == 1


def test_child_support_is_never_counted_twice(conn, tmp_path):
    load(conn, tmp_path, LEDGER)
    support.add_child(conn, "Alice")
    taxes.ask(conn, Fake(), 2026)
    tx = taxes.leads(conn, 2026)[0].proposed[0].transaction_id
    assert support.assign(conn, tx, [1])
    assert tx not in [o.transaction_id for o in taxes.leads(conn, 2026)[0].proposed]
    fake = Fake()
    assert taxes.ask(conn, fake, 2026) == 1


def test_the_one_button_asks_both(client, data, tmp_path, monkeypatch):
    load(connect(data / "finance.sqlite"), tmp_path, LEDGER)
    monkeypatch.setenv("LLM_API_KEY", "invented")
    asked = []

    class Both(Fake):
        def ask(self, system, user, name, schema):
            asked.append(name)
            return {"proposals": [], "boxes": []} if name == "support" else super().ask(system, user, name, schema)

    monkeypatch.setattr(llm, "OpenAI", Both)
    page = client.post("/support/ask", data={"year": "2026"}).text  # no child listed: donations all the same
    assert asked == ["taxes"] and "2 opération(s) proposée(s)" in page and "case 7UF" in page
    tx = [o.transaction_id for o in taxes.leads(connect(data / "finance.sqlite"), 2026)[0].proposed]
    kept = {"year": "2026", "do": "keep", "tx": [tx[0]], "seen": tx}
    assert client.post("/support/leads", data=kept, follow_redirects=False).status_code == 303
    assert client.post("/support/leads", data=kept).status_code == 400
    csv = client.get("/support/export.csv", params={"year": "2026"}).content.decode("utf-8-sig")
    assert "Autres dons;7UF;20,00;reçu à garder" in csv
    assert client.post("/support/leads", data={"release": tx[0]}, follow_redirects=False).status_code == 303
