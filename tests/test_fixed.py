from personal_finance import advice, budget, fixed, service
from personal_finance.store import connect

from test_budget import HISTORY, load
from test_pages import client, data  # noqa: F401 - fixtures


def debit(conn):
    return next(r for r in budget.recurring(conn) if r.amount_cents < 0)


class Fake:
    def __init__(self, *entries):
        self.entries, self.sent = list(entries), []

    def ask(self, system, user, name, schema):
        self.sent.append(user)
        return {"debits": self.entries}


def test_a_mark_counts_in_the_charges_and_the_month(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    assert budget.survival_spending(conn, "2026-03") == {}
    assert fixed.save(conn, {debit(conn).key: ("subscription", True), "unknown": ("loan", True)}) == 1
    assert (debit(conn).kind, debit(conn).survival) == ("subscription", True)
    assert [c.survival_cents for c in budget.usual_charges(conn)[1]] == [1000]
    assert budget.survival_spending(conn, "2026-03") == {"Divers": 1000}
    service.rename_account(conn, "main", "courant")
    assert debit(conn).survival  # tied to the account, not to its name
    fixed.save(conn, {debit(conn).key: ("", False)})
    assert not debit(conn).survival


def test_proposals_wait_for_the_owner(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    llm = Fake({"id": 0, "kind": "housing", "survival": True}, {"id": 9, "kind": "loan", "survival": True})
    assert fixed.propose(conn, llm) == 1
    assert "AB12" not in llm.sent[0] and "EF56" not in llm.sent[0]
    item = debit(conn)
    assert (item.kind, item.survival, item.proposed_kind, item.proposed_survival) == (None, False, "housing", True)
    assert budget.survival_spending(conn, "2026-03") == {}


def test_advice_never_aims_below_survival(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    fixed.save(conn, {debit(conn).key: ("housing", True)})

    class Low:
        def ask(self, *args):
            return {"answer": "", "proposals": [{"id": 0, "monthly_target": 5, "reason": ""}]}

    assert advice.ask(conn, Low()) == 0


def test_pages(client, data, tmp_path):
    conn = connect(data / "finance.sqlite")
    load(conn, tmp_path, HISTORY)
    before = client.get("/budget").text
    assert "À classer" in before and 'class="survival"' not in client.get("/").text
    key = debit(conn).key
    done = client.post("/budget/recurring", data={"key": key, "kind": "subscription", "survival": key})
    assert "<h3>Abonnements : 10,00\xa0€ par mois, 120,00\xa0€ par an</h3>" in done.text
    assert '<rect class="survival"' in done.text
    march = client.get("/", params={"month": "2026-03"}).text
    assert '<rect class="survival"' in march and "Survie administrative 10,00\xa0€" in march
    assert client.post("/budget/recurring", data={"key": key, "kind": "<x>"}).status_code == 400
