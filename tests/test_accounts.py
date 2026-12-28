from personal_finance import advice, checks, service
from personal_finance.store import connect

from test_budget import HISTORY, load, row
from test_pages import client, data  # noqa: F401 - fixtures

CARDS = [("04/04/2026", "ACHAT EXEMPLE", "-12,00", "XXXXXXXXXXXX0001", "Divers", "Divers")]


def test_balance_history_fills_quiet_months(conn, tmp_path):
    load(conn, tmp_path, [row("05/04/2026", "B EXEMPLE", "-5,00", "95,00"),
                          row("10/01/2026", "A EXEMPLE", "-10,00", "100,00")])
    assert service.balance_history(conn) == {
        "main": [("2026-01", 10000), ("2026-02", 10000), ("2026-03", 10000), ("2026-04", 9500)]}


def test_rename_keeps_decisions(conn, tmp_path):
    later = [row("18/05/2026", "AUTRE EXEMPLE", "-1,00")] + HISTORY
    load(conn, tmp_path, later)
    late = next(f for f in checks.findings(conn) if f.kind == "missing")
    assert checks.mark(conn, late.key, "normal")
    checks.rename_account(conn, "main", " courant ")
    renamed = next(f for f in checks.findings(conn) if f.kind == "missing")
    assert renamed.account == "courant" and renamed.verdict == "normal"


def test_accounts_page(client, data, tmp_path):
    load(connect(data / "finance.sqlite"), tmp_path, HISTORY, CARDS)
    home = client.get("/").text
    assert "Total des soldes" in home and "Disponible aujourd’hui" in home and 'class="subcards"' in home
    assert 'value="2026-04" selected' in home and "Solde en fin de mois" not in home
    history = client.get("/history").text
    assert "Solde en fin de mois : main" in history and "sur 4 mois" in history
    january = client.get("/", params={"month": "2026-01"}).text
    assert 'value="2026-01" selected' in january
    assert 'href="/?month=2026-02#month"' in client.get("/history").text  # a month of the chart opens it here
    assert 'value="2026-04" selected' in client.get("/", params={"month": "<x>"}).text
    form = {"account": "main", "name": "<courant>"}
    assert client.post("/accounts/rename", data=form, follow_redirects=False).status_code == 303
    assert "&lt;courant&gt;" in client.get("/").text and "<courant>" not in client.get("/").text
    assert "inconnu" in client.post("/accounts/rename", data=form).text
    assert client.post("/accounts/rename", data={"account": "<courant>", "name": " "}).status_code == 400


def test_targets_beside_the_spending(client, data, tmp_path):
    conn = connect(data / "finance.sqlite")
    load(conn, tmp_path, HISTORY)  # "Divers": 90 € in March, 3 € in April
    assert "Aucun objectif" in client.get("/").text
    advice.set_target(conn, "Divers", 5000)
    advice.set_target(conn, "Vacances", 2000)  # nothing spent: still shown
    april = client.get("/").text
    assert "reste 47,00\xa0€" in april and 'class="left"' in april and 'class="over"' not in april
    assert "Vacances" in april and "reste 20,00\xa0€" in april
    march = client.get("/", params={"month": "2026-03"}).text
    assert "dépassement de 40,00\xa0€" in march and 'class="over"' in march and "1 dépassée." in march


def test_a_category_opens_its_operations(client, data, tmp_path):
    load(connect(data / "finance.sqlite"), tmp_path, HISTORY)
    march = client.get("/", params={"month": "2026-03"}).text
    link = "/transactions?category=Divers&amp;since=2026-03-01&amp;until=2026-03-31"
    assert f'href="{link}"' in march
    listed = client.get(link.replace("&amp;", "&")).text
    assert "20/03/2026" in listed and "08/04/2026" not in listed


def test_grouped_categories_have_their_own_links(client, data, tmp_path):
    rows = [row(f"{i + 1:02d}/03/2026", f"ACHAT {i}", f"-{20 - i},00") for i in range(10)]
    rows = [(r[0], r[1], r[2], f"Cat{i}" if i < 9 else "", "", r[5]) for i, r in enumerate(rows)]
    load(connect(data / "finance.sqlite"), tmp_path, rows[::-1])
    home = client.get("/").text
    assert "category=Cat8&amp;since=2026-03-01" in home and "sans catégorie 11,00" in home
    assert '<a class="row" href="/transactions?category=Cat0&amp;' in home


def test_deleting_an_account_takes_its_cards_and_decisions(conn, tmp_path):
    load(conn, tmp_path, [row("18/05/2026", "AUTRE EXEMPLE", "-1,00")] + HISTORY, CARDS)
    late = next(f for f in checks.findings(conn) if f.kind == "missing")
    assert checks.mark(conn, late.key, "normal")
    first = conn.execute("SELECT MIN(id) FROM transactions").fetchone()[0]
    conn.execute("INSERT INTO checks (key, verdict) VALUES (?, 'normal')", (f"new:{first}",))
    assert service.deletion(conn, "main")["operations"] == 13
    assert checks.delete_account(conn, "main") == 13
    assert service.list_accounts(conn) == [] and service.count_transactions(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0] == 0


def test_deleting_the_last_card_counts_its_statement_again(conn, tmp_path):
    load(conn, tmp_path, [row("31/01/2026", "RELEVE CARTE", "-100,00")], CARDS)
    card = next(a["label"] for a in service.list_accounts(conn) if a["kind"] == "card")
    checks.delete_account(conn, card)
    assert [a["label"] for a in service.list_accounts(conn)] == ["main"]
    assert conn.execute("SELECT is_internal FROM transactions").fetchone()[0] == 0


def test_deletion_asks_first(client, data, tmp_path):
    load(connect(data / "finance.sqlite"), tmp_path, HISTORY)
    asked = client.get("/accounts/delete", params={"account": "main"}).text
    assert "11 opérations effacées" in asked and 'name="sure"' in asked
    client.post("/accounts/delete", data={"account": "main"})
    assert "Total des soldes" in client.get("/").text
    done = client.post("/accounts/delete", data={"account": "main", "sure": "1"})
    assert "Compte supprimé" in done.text and "Aucun compte" in done.text
    assert client.post("/accounts/delete", data={"account": "main", "sure": "1"}).status_code == 400
