"""A CSV of a bank never seen: read once by the AI advisor (faked here), then remembered."""

import pytest

from fastapi.testclient import TestClient

from personal_finance import layouts, llm, service
from personal_finance.web import auth
from personal_finance.web.app import app

import synth

COLUMNS = dict.fromkeys(layouts.FIELDS, "") | {"date": "Booked", "label": "Details", "amount": "Value"}
ANSWER = {"delimiter": ",", "date_format": "%Y-%m-%d", "decimal_separator": ".", "kind": "checking",
          "invert_amounts": False, "columns": COLUMNS}


class Advisor:
    def __init__(self, **changes):
        self.answer, self.sent = ANSWER | changes, []

    def ask(self, system, user, name, schema):
        self.sent.append(user)
        return self.answer


def other_bank(tmp_path, sign=1, name="x.csv"):
    lines = ["Account 12345678901,,", "Booked,Details,Value"]
    lines += [f"{d[:4]}-{d[4:6]}-{d[6:]},{label},{sign * float(a):.2f}" for d, a, _, label in synth.CHECKING_OFX]
    return synth.write(tmp_path / name, "\n".join(lines) + "\n", "utf-8")


@pytest.fixture
def ledger(conn, tmp_path):
    f = synth.write(tmp_path / "x.ofx", synth.ofx(synth.CHECKING_OFX), "cp1252")
    service.import_file(conn, f, account="main")
    return conn


def test_a_new_layout_is_asked_once_then_remembered(ledger, tmp_path):
    advisor = Advisor()
    first = service.import_file(ledger, other_bank(tmp_path), account="main", client=advisor)
    assert (first.inserted, first.merged) == (0, 4) and first.learned["amount"] == "Value"
    assert "12345678901" not in advisor.sent[0]
    again = service.import_file(ledger, other_bank(tmp_path), account="main")  # no advisor needed
    assert (again.inserted, again.merged, again.learned) == (0, 4, {})


@pytest.mark.parametrize("changes", [
    {"invert_amounts": True},  # every operation would be added a second time
    {"date_format": "%d/%m/%Y"},
    {"columns": COLUMNS | {"amount": "Nope"}},
    {"columns": COLUMNS | {"label": ""}},
])
def test_a_wrong_answer_imports_and_remembers_nothing(ledger, tmp_path, changes):
    with pytest.raises(ValueError, match="could not be recognised"):
        service.import_file(ledger, other_bank(tmp_path), account="main", client=Advisor(**changes))
    assert service.count_transactions(ledger) == 4
    assert layouts.known(ledger, other_bank(tmp_path)) is None


def test_shipped_layouts_are_recognised_without_the_advisor(ledger, tmp_path):
    f = synth.write(tmp_path / "a.csv", synth.account_csv(synth.CHECKING_CSV), "latin-1")
    assert layouts.known(ledger, f).name == "credit-mutuel-account"
    card = synth.write(tmp_path / "c.csv", synth.card_csv(synth.CARD_CSV), "latin-1")
    assert layouts.known(ledger, card).name == "credit-mutuel-card"


def test_the_import_page_learns_a_new_layout(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", "owner@gmail.com")
    monkeypatch.setenv("LLM_API_KEY", "invented")
    fake = Advisor()
    monkeypatch.setattr(llm, "OpenAI", lambda: fake)
    client = TestClient(app, base_url="https://testserver")
    client.cookies.set(auth.SESSION_COOKIE, auth._signer("session").sign("owner@gmail.com").decode())
    client.post("/import", files={"file": ("x.ofx", synth.ofx(synth.CHECKING_OFX).encode("cp1252"))},
                data={"account": "main"})
    assert 'name="profile" required' not in client.get("/settings").text
    content = other_bank(tmp_path).read_bytes()
    for expected in ("Nouveau format mémorisé", "4 déjà connues"):
        r = client.post("/import", files={"file": ("x.csv", content)}, data={"account": "main"})
        assert r.status_code == 200 and expected in r.text
    assert len(fake.sent) == 1
