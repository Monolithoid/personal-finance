from datetime import date

from personal_finance import checks, llm
from personal_finance.store import connect

from test_budget import load, row
from test_pages import client, data  # noqa: F401 - fixtures


def monthly(label, amounts):
    """One debit or credit on the 10th of each month from January 2026."""
    return [row(f"10/{m:02d}/2026", label, a) for m, a in enumerate(amounts, 1)]


def ledger(*groups):
    rows = [r for g in groups for r in g]
    return sorted(rows, key=lambda r: r[0].split("/")[::-1], reverse=True)


# invented
HISTORY = ledger(
    monthly("PRLV FORFAIT EXEMPLE", ["-10,00"] * 5 + ["-13,00"]),
    monthly("VIR EMPLOYEUR EXEMPLE", ["1500,00"] * 5),
    monthly("COURSES EXEMPLE", ["-20,00", "-22,00", "-19,00", "-21,00", "-90,00"]),
    [row("08/06/2026", "ACHAT UNIQUE EXEMPLE", "-45,00"), row("09/06/2026", "ACHAT UNIQUE EXEMPLE", "-45,00")],
    [row("25/06/2026", "AUTRE", "-1,00")],
)


def kinds(conn):
    return {(f.kind, f.amount_cents) for f in checks.findings(conn)}


def test_each_rule(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    assert kinds(conn) == {
        ("double", -4500), ("increase", -1300), ("missing", 150000), ("unusual", -9000), ("new", -4500),
    }
    increase = next(f for f in checks.findings(conn) if f.kind == "increase")
    assert increase.usual_cents == -1000


def test_paying_twice_by_habit_is_not_a_double(conn, tmp_path):
    rows = [row(f"{d:02d}/{m:02d}/2026", "CAFE EXEMPLE", "-6,00") for m in (6, 5, 4) for d in (2, 1)]
    load(conn, tmp_path, rows)
    assert [f.on for f in checks.findings(conn) if f.kind == "double"] == [date(2026, 5, 2)]


def test_decisions_are_remembered(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    double = next(f for f in checks.findings(conn) if f.kind == "double")
    assert checks.mark(conn, double.key, checks.VERIFY)
    load(conn, tmp_path, [row("25/12/2026", "AUTRE", "-1,00")])  # the finding is now old
    assert [f.key for f in checks.findings(conn) if f.kind == "double"] == [double.key]
    assert checks.mark(conn, double.key, checks.NORMAL)
    assert not [f for f in checks.findings(conn) if f.kind == "double"]
    assert not checks.mark(conn, "double:999999", checks.NORMAL)


class Fake:
    def ask(self, system, user, name, schema):
        self.user = user
        return {"summary": "Synthèse <inventée>", "findings": [
            {"id": 0, "advice": "verify", "reason": "raison"}, {"id": 999, "advice": "normal", "reason": "x"}]}


def test_llm_gets_no_date_nor_account_and_marks_nothing(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    fake = Fake()
    assert checks.analyse(conn, fake, "regarde les abonnements") == 1
    assert "2026" not in fake.user and "main" not in fake.user and "regarde les abonnements" in fake.user
    first = checks.findings(conn)[0]
    assert (first.advice, first.note, first.verdict) == ("verify", "raison", None)
    assert checks.summary(conn) == "Synthèse <inventée>"


def test_page(client, data, tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert "Rien à regarder" in client.get("/checks").text
    conn = connect(data / "finance.sqlite")
    load(conn, tmp_path, HISTORY)
    text = client.get("/checks").text
    assert "Doubles débits possibles" in text and "Conseiller IA non configuré" in text
    count = sum(f.verdict != checks.NORMAL for f in checks.findings(conn))
    assert f">Vérifications ({count})</a>" in client.get("/").text  # told on the tab
    assert text.index("Doubles débits possibles") < text.index("<summary>Demander l’avis du Conseiller IA")
    key = checks.findings(conn)[0].key
    assert client.post("/checks", data={"normal": key}, follow_redirects=False).status_code == 303
    assert "Jugés normaux (1)" in client.get("/checks").text
    assert client.post("/checks", data={"normal": "nothing"}).status_code == 400
    assert client.post("/checks/analyse").status_code == 400
    monkeypatch.setenv("LLM_API_KEY", "invented")
    monkeypatch.setattr(llm, "OpenAI", Fake)
    text = client.post("/checks/analyse", data={"instruction": "x"}).text
    assert "Synthèse &lt;inventée&gt;" in text
