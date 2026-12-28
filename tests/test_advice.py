import json
from datetime import date

from personal_finance import advice, budget, llm
from personal_finance.store import connect

from test_budget import HISTORY, load
from test_pages import client, data  # noqa: F401 - fixtures


def test_purchase_and_subscription(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    advice.set_margin(conn, 50000)
    s = advice.situation(conn)
    # lowest expected balance, the day before the salary: 2 000 € less 10 € and 26 days of a 32 € month
    assert s.spare_cents == 200000 - 1000 - 2773 - 50000
    assert s.left_cents == 145800  # the median of 1 458, 1 490 and 1 410 €
    assert advice.purchase(s, 100000).now
    assert advice.purchase(s, 300000).months == 2
    assert advice.subscription(s, 150000) == -4200


def test_savings_are_kept_aside_like_the_margin(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    advice.set_margin(conn, 50000)
    before = advice.situation(conn)
    advice.set_savings(conn, 100000)
    s = advice.situation(conn)
    assert s.spare_cents == before.spare_cents - 100000
    assert s.left_cents == before.left_cents and advice.subscription(s, 50000) == 145800 - 100000 - 50000
    assert advice.purchase(s, 100000).months == 2  # 45 800 cents a month left for it
    path = budget.balance_path(s.projection, sum(c.everyday_cents for c in s.charges))
    assert s.month_end == date(2026, 4, 30)
    assert s.savable_cents == path[(s.month_end - s.projection.as_of).days] - 50000
    advice.set_savings(conn, 200000)
    assert advice.purchase(advice.situation(conn), 300000).months is None


class Fake:
    subjects = []

    def ask(self, system, user, name, schema):
        if name == "advice_subjects":
            self.choices = json.loads(user)
            return {"subjects": self.subjects}
        self.sent = json.loads(user)
        shop = next(c for c in self.sent["categories"] if c["usual_month"] > 0)
        return {"answer": "Réponse <inventée>", "proposals": [
            {"id": shop["id"], "monthly_target": 30, "reason": "raison"},
            {"id": 99, "monthly_target": 1, "reason": "x"}, {"id": -1, "monthly_target": 1, "reason": "x"}]}


def test_proposals_apply_only_when_adopted(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    fake = Fake()
    assert advice.ask(conn, fake, "économiser", price_cents=100) == 1
    assert fake.sent["purchase"]["affordable_now"] and "2026-04-" not in json.dumps(fake.sent)  # no operation date
    assert [m["month"] for m in fake.sent["latest_complete_months_oldest_first"]] == ["2026-01", "2026-02", "2026-03"]
    labels = {g["label"]: g for g in fake.sent["operations_by_label"]}
    shop = labels["COMMERCE EXEMPLE"]  # January and March; April is not complete
    assert (shop["operations"], shop["months_present"], shop["total"]) == (3, 2, -112.0)
    assert len(labels) == 3 and not any(c.isdigit() for label in labels for c in label)
    line = advice.lines(conn, advice.situation(conn))[0]
    assert (line.target_cents, line.proposed_cents, line.saving_cents) == (None, 3000, 1200)
    assert not advice.decide(conn, line.category, 2999, True)
    assert advice.decide(conn, line.category, 3000, True)
    line = advice.lines(conn, advice.situation(conn))[0]
    assert (line.target_cents, line.proposed_cents) == (3000, None)


def test_what_a_request_is_about_is_sent_in_detail(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    fake = Fake()
    advice.ask(conn, fake, "mes courses au commerce ?")
    assert "subjects_in_detail" not in fake.sent  # nothing picked
    shop = next(c["id"] for c in fake.choices["labels"] if c["label"] == "COMMERCE EXEMPLE")
    fake.subjects = [{"name": "Commerce", "label_ids": [shop, 999], "categories": ["inconnue"]}]
    advice.ask(conn, fake, "mes courses au commerce ?")
    found, = fake.sent["subjects_in_detail"]
    assert [m["spent"] for m in found["months"]] == [32.0, 0.0, 80.0, 3.0]
    weeks = {w["week"]: w["spent"] for w in found["weeks_by_monday"]}
    # the ledger starts on a Friday: that week is left out; the latest one stops on a Wednesday
    assert min(weeks) == "2026-01-05" and weeks["2026-03-16"] == 80.0 and weeks["2026-04-06"] == 3.0
    assert found["latest_week_is_incomplete"]
    assert found["average_per_complete_week"] == {
        "latest_8_weeks": 10.0, "the_8_weeks_before": 5.0,  # only five are left before
        "all_13_weeks_listed": round(105 / 13, 2)}
    assert [o["date"] for o in found["latest_operations"]] == ["2026-01-02", "2026-01-12", "2026-03-20", "2026-04-08"]


def test_pages(client, data, tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert "inconnu" not in client.get("/advice").text  # the figures are on the home page
    conn = connect(data / "finance.sqlite")
    load(conn, tmp_path, HISTORY)
    assert client.post("/profile/margin", data={"margin": "500,50"}, follow_redirects=False).status_code == 303
    assert advice.get_margin(conn) == 50050 and 'value="500,50"' in client.get("/settings").text
    assert client.post("/profile/margin", data={"margin": "beaucoup"}).status_code == 400
    assert client.post("/profile/savings", data={"savings": "300"}, follow_redirects=False).status_code == 303
    assert advice.get_savings(conn) == 30000 and 'value="300,00"' in client.get("/settings").text
    assert client.post("/profile/savings", data={"savings": "beaucoup"}).status_code == 400
    assert "Épargne possible au 30/04/2026" in client.get("/").text
    for path in ("/advice", "/budget", "/history"):
        assert "Épargne possible au" not in client.get(path).text  # each figure shows once
    assert "possible maintenant" in client.post("/advice", data={"price": "10"}).text
    assert client.post("/advice", data={"price": "-1"}).status_code == 400
    form = {"category": ["Divers"], "was": [""], "target": ["25"], "save": "1"}
    assert client.post("/advice/targets", data=form, follow_redirects=False).status_code == 303
    shown = client.get("/advice").text
    assert 'value="25,00"' in shown and 'aria-hidden="true"></span>Divers</span>' in shown
    assert client.post("/advice/targets", data={**form, "target": ["x"]}).status_code == 400
    monkeypatch.setenv("LLM_API_KEY", "invented")
    monkeypatch.setattr(llm, "OpenAI", Fake)
    page = client.get("/advice").text
    assert "Me conseiller" in page and "Fondé sur 3 mois complets, de janv. 2026 à mars 2026" in page
    assert "Réponse &lt;inventée&gt;" in client.post("/advice/ask").text  # nothing asked
    sent = []
    monkeypatch.setattr(llm, "OpenAI", lambda: sent.append(Fake()) or sent[-1])
    page = client.post("/advice/ask", data={"instruction": "les <vacances>"}).text
    assert sent[-1].sent["owner_request"] == "les <vacances>"
    assert page.count("les &lt;vacances&gt;</textarea>") == 1  # refills its own box only
    text = client.post("/advice/ask", data={"instruction": "x"}).text
    assert "Réponse &lt;inventée&gt;" in text and 'name="adopt"' in text
    kept = {"category": ["Divers"], "was": ["25,00"], "target": ["25,00"]}
    adopt = json.dumps(["Divers", 3000])
    assert client.post("/advice/targets", data={**kept, "adopt": adopt}, follow_redirects=False).status_code == 303
    assert 'value="30,00"' in client.get("/advice").text
