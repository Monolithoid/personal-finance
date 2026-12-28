from datetime import date

from personal_finance import budget, service
from personal_finance.store import connect

import synth
from test_pages import client, data  # noqa: F401 - fixtures


def load(conn, tmp_path, account, cards=()):
    service.import_file(conn, synth.write(tmp_path / "a.csv", synth.account_csv(account), "latin-1"),
                        profile="credit-mutuel-account", account="main")
    if cards:
        service.import_file(conn, synth.write(tmp_path / "c.csv", synth.card_csv(list(cards)), "latin-1"),
                            profile="credit-mutuel-card", account="main")


def row(day, label, amount, balance="1000,00"):
    return (day, label, amount, "Divers", "Divers", balance)


HISTORY = [  # newest first, invented
    row("08/04/2026", "COMMERCE EXEMPLE", "-3,00", "2000,00"),
    row("05/04/2026", "VIR EMPLOYEUR EXEMPLE SALAIRE AVRIL", "1500,00", "2003,00"),
    row("20/03/2026", "COMMERCE EXEMPLE", "-80,00"),
    row("10/03/2026", "PRLV ABONNEMENT EXEMPLE REF AB12", "-10,00"),
    row("05/03/2026", "VIR EMPLOYEUR EXEMPLE SALAIRE MARS", "1500,00"),
    row("10/02/2026", "PRLV ABONNEMENT EXEMPLE REF CD34", "-10,00"),
    row("05/02/2026", "VIR EMPLOYEUR EXEMPLE SALAIRE FEVRIER", "1500,00"),
    row("12/01/2026", "COMMERCE EXEMPLE", "-25,00"),
    row("10/01/2026", "PRLV ABONNEMENT EXEMPLE REF EF56", "-10,00"),
    row("05/01/2026", "VIR EMPLOYEUR EXEMPLE SALAIRE JANVIER", "1500,00"),
    row("02/01/2026", "COMMERCE EXEMPLE", "-7,00"),
]


def test_recurring_operations_ignore_month_names_and_references(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    found = {r.amount_cents: r for r in budget.recurring(conn)}
    assert set(found) == {150000, -1000}  # the shop comes back, but not regularly
    assert found[-1000].months == 1 and found[-1000].next == date(2026, 4, 10)


def test_a_stopped_subscription_is_forgotten(conn, tmp_path):
    later = [row("30/06/2026", "AUTRE EXEMPLE", "-1,00")] + HISTORY
    load(conn, tmp_path, later)
    assert budget.recurring(conn) == []


def test_projection(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    p = budget.projection(conn)
    assert (p.as_of, p.balance_cents) == (date(2026, 4, 8), 200000)
    assert [(u.on, u.item.amount_cents) for u in p.upcoming] == [(date(2026, 4, 10), -1000), (date(2026, 5, 5), 150000)]
    assert p.result_cents == 200000 - 1000 + 150000


def test_card_owed_starts_after_the_purchases_of_the_last_statement(conn, tmp_path):
    cards = [
        ("29/01/2026", "ACHAT C", "-5,00", synth.CARD, "Divers", "Divers"),  # before the debit, not in it
        ("20/01/2026", "ACHAT B", "-40,00", synth.CARD, "Divers", "Divers"),
        ("03/01/2026", "ACHAT A", "-60,00", synth.CARD, "Divers", "Divers"),
        ("03/02/2026", "ACHAT D", "-7,00", synth.CARD, "Divers", "Divers"),
    ]
    load(conn, tmp_path, [row("31/01/2026", "RELEVE CARTE", "-100,00")], cards)
    due = budget.card_due(conn)
    assert (due.cents, due.since, due.exact) == (1200, date(2026, 1, 29), True)


def test_card_owed_is_a_guess_when_the_statement_is_not_found(conn, tmp_path):
    cards = [("03/02/2026", "ACHAT D", "-7,00", synth.CARD, "Divers", "Divers")]
    load(conn, tmp_path, [row("31/01/2026", "RELEVE CARTE", "-100,00")], cards)
    due = budget.card_due(conn)
    assert (due.cents, due.exact) == (700, False)


def test_a_card_never_seen_debited_owes_nothing(conn, tmp_path):
    cards = [("03/02/2026", "ACHAT D", "-7,00", synth.CARD, "Divers", "Divers")]
    load(conn, tmp_path, [row("31/01/2026", "AUTRE", "-1,00")], cards)
    due = budget.card_due(conn)
    assert (due.cents, due.statement) == (0, False)


def test_only_complete_months(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    months = budget.months_overview(conn)
    assert [m["month"] for m in months] == ["2026-01", "2026-02", "2026-03"]
    assert months[1] == {"month": "2026-02", "income": 150000, "spending": 1000, "left": 149000}


def test_usual_charges_split_fixed_from_everyday(conn, tmp_path):
    load(conn, tmp_path, HISTORY)
    months, charges = budget.usual_charges(conn)
    assert months == ["2026-01", "2026-02", "2026-03"]
    # the shop: 32 in January, nothing in February, 80 in March
    assert [(c.fixed_cents, c.everyday_cents) for c in charges] == [(1000, 3200)]
    p = budget.projection(conn)
    path = budget.balance_path(p, 3000)
    assert (path[0], path[-1], len(path)) == (200000, p.result_cents - 3000, 31)


def test_page(client, data, tmp_path):
    assert "Aucun solde connu" in client.get("/budget").text
    load(connect(data / "finance.sqlite"), tmp_path, HISTORY)
    text = client.get("/budget").text
    assert "Prélèvements et revenus réguliers" in text and "PRLV ABONNEMENT EXEMPLE" in text
    assert "<th>Catégorie</th>" in text and "Divers</span>" in text and text.count("<tfoot><tr><td class=\"\">TOTAL") == 2
    assert 'class="balance"' in text and "Charges d’un mois habituel" not in text
    history = client.get("/history").text
    assert "Charges d’un mois habituel" in history and 'class="timeline"' in history
