from dataclasses import replace

from personal_finance import advice, budget, service, survival
from personal_finance.store import connect

from test_budget import HISTORY, load, row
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
    assert budget.survival_spending(conn) == {}
    survival.save(conn, {debit(conn).key: True, "unknown": True})
    assert debit(conn).survival
    assert [c.survival_cents for c in budget.usual_charges(conn)[1]] == [1000]
    assert budget.survival_spending(conn)["2026-03"] == {"Divers": 1000}
    service.rename_account(conn, "main", "courant")
    assert debit(conn).survival  # tied to the account, not to its name
    survival.save(conn, {debit(conn).key: False})
    assert not debit(conn).survival


def test_expected_survival_only_after_the_latest_payment_and_when_due(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    survival.save(conn, {debit(conn).key: True})
    months = ["2026-02", "2026-03", "2026-04", "2026-05"]
    assert budget.survival_expected(budget.recurring(conn), months) == {"2026-04": {"Divers": 1000},
                                                                      "2026-05": {"Divers": 1000}}
    quarterly = replace(debit(conn), months=3)
    assert list(budget.survival_expected([quarterly], months + ["2026-06"])) == ["2026-06"]


def test_proposals_wait_for_the_owner(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    llm = Fake({"id": 0, "survival": True}, {"id": 9, "survival": True})
    assert survival.propose(conn, llm) == 1
    assert "AB12" not in llm.sent[0] and "EF56" not in llm.sent[0]
    assert (debit(conn).survival, debit(conn).proposed_survival) == (False, True)
    assert budget.survival_spending(conn) == {}
    survival.save(conn, {debit(conn).key: False})  # refused: not asked again
    assert not debit(conn).proposed_survival and survival.propose(conn, llm) == 0 and len(llm.sent) == 1


def test_advice_never_aims_below_survival(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    survival.save(conn, {debit(conn).key: True})

    class Low:
        def ask(self, *args):
            return {"answer": "", "proposals": [{"id": 0, "monthly_target": 5, "reason": ""}]}

    assert advice.ask(conn, Low()) == 0


def test_subscriptions_are_what_is_filed_as_such(conn, tmp_path):
    rows = [("10/03/2026", "PRLV FLUX EXEMPLE", "-10,00", "Loisirs", "Abonnements", "100,00"),
            row("08/03/2026", "PRLV LOYER EXEMPLE", "-500,00"),
            ("10/02/2026", "PRLV FLUX EXEMPLE", "-9,00", "Loisirs", "Abonnements", "100,00"),
            ("10/03/2025", "ANCIEN EXEMPLE", "-5,00", "Abonnement", "", "100,00")]
    load(conn, tmp_path, rows)
    found = budget.subscriptions(conn)
    assert [(s.label, s.last_cents, s.count, s.total_cents) for s in found] == [("PRLV FLUX EXEMPLE", -1000, 2, -1900)]


def test_pages(client, data, tmp_path):
    conn = connect(data / "finance.sqlite")
    load(conn, tmp_path, HISTORY)
    subscribed = client.get("/budget?vue=abonnements").text
    assert 'aria-current="true">Abonnements</a>' in subscribed and "<h2>Prélèvements et revenus réguliers</h2>" in subscribed
    assert 'class="survival"' not in client.get("/").text
    key = debit(conn).key
    done = client.post("/budget/survival", data={"key": key, "survival": key})
    assert "de survie administrative" in done.text
    assert '<rect class="survival"' in client.get("/history").text
    march = client.get("/", params={"month": "2026-03"}).text
    history = client.get("/history").text
    assert history.count('<rect class="survival" x="15"') == 4 and "mars 2026 · survie administrative" in history
    assert '<rect class="survival"' in march and "Survie administrative 10,00\xa0€" in march
    april = client.get("/").text  # the debit of April is not there yet
    assert "Survie administrative 10,00\xa0€ · 10,00\xa0€ pas encore payés" in april
    assert '<rect class="survival"' in april and "dont 10,00\xa0€ pas encore payés" in april
    client.post("/budget/survival", data={"key": key})
    assert "de survie administrative" not in client.get("/budget").text
