import re
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from personal_finance import service
from personal_finance.store import connect
from personal_finance.web import auth, french, layout, pages
from personal_finance.web.app import app

import synth

OWNER = "owner@gmail.com"


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", OWNER)
    monkeypatch.delenv("EXPORT_REMINDER_DAYS", raising=False)
    return tmp_path


@pytest.fixture
def client(data):
    c = TestClient(app, base_url="https://testserver")
    c.cookies.set(auth.SESSION_COOKIE, auth._signer("session").sign(OWNER).decode())
    return c


def known_from_ofx(label):
    """An account as an OFX import leaves it, which a CSV file may then complete."""
    conn = connect()
    conn.execute("INSERT OR IGNORE INTO accounts (label, kind, ref) VALUES (?, 'checking', ?)", (label, f"REF-{label}"))
    conn.commit()
    conn.close()


def send(client, name, content, **fields):
    if name.endswith(".csv") and fields.get("account"):
        known_from_ofx(fields["account"])
    return client.post("/import", files={"file": (name, content)}, data=fields)


def ofx_bytes():
    return synth.ofx(synth.CHECKING_OFX, {synth.CARD: synth.CARD_OFX}).encode("cp1252")


def csv_bytes():
    return synth.account_csv(synth.CHECKING_CSV).encode("latin-1")


def count(data):
    return service.count_transactions(connect(data / "finance.sqlite"))


@pytest.mark.parametrize("path", ["/", "/backup", "/budget", "/advice", "/checks", "/transactions", "/import"])
def test_visitors_are_sent_to_sign_in(data, path):
    r = TestClient(app).get(path, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/signin"


def test_visitors_cannot_import_or_download(data):
    anonymous = TestClient(app)
    assert send(anonymous, "x.ofx", ofx_bytes()).status_code == 401
    assert anonymous.get("/export-reminder.ics").status_code == 401
    assert not (data / "finance.sqlite").exists()


def test_import_then_browse(client, data):
    assert "Rien n’a encore été importé" in client.get("/").text
    r = send(client, "x.ofx", ofx_bytes(), account="main")
    assert r.status_code == 200 and "6 nouvelles" in r.text
    r = send(client, "x.csv", csv_bytes(), profile="credit-mutuel-account", account="main")
    assert "0 nouvelles, 4 déjà connues" in r.text
    home = client.get("/").text
    assert "main" in home and "1\u202f324,71\u00a0€" in home
    listing = client.get("/transactions", params={"q": "streaming"}).text
    assert "1 opérations, page 1 sur 1" in listing and "BOULANGERIE" not in listing
    for text in (home, client.get("/transactions").text, r.text):
        assert "ACCT0000001" not in text and synth.CARD not in text


def test_uploaded_file_name_is_not_shown_or_stored(client, data):
    r = send(client, "secretname123.ofx", ofx_bytes(), account="main")
    assert "secretname123" not in r.text
    assert b"secretname123" not in (data / "finance.sqlite").read_bytes()


@pytest.mark.parametrize(
    "name, fields, reason",
    [
        ("x.txt", {}, "seuls les fichiers .ofx et .csv"),
        ("x.csv", {}, "importez d’abord"),
        ("x.ofx", {"account": "a" * 41}, "au plus 40"),
        ("x.csv", {"account": "main"}, "format CSV inconnu"),
        ("x.ofx", {}, "aucune opération trouvée"),
    ],
)
def test_refused_files_change_nothing(client, data, name, fields, reason):
    r = send(client, name, b"not a bank export", **fields)
    assert r.status_code == 400 and reason in r.text
    assert count(data) == 0


@pytest.mark.parametrize("name", ["x.ofx", "x.csv"])
def test_a_file_without_operations_is_not_an_import(client, data, name):
    content = synth.account_csv([]).encode("latin-1") if name.endswith("csv") else b"nothing"
    r = send(client, name, content, profile="credit-mutuel-account", account="typo")
    assert r.status_code == 400 and "aucune opération trouvée" in r.text
    conn = connect(data / "finance.sqlite")
    # the refused file adds nothing to what was there before it
    assert [a["label"] for a in service.list_accounts(conn)] == (["typo"] if name.endswith("csv") else [])
    assert service.count_transactions(conn) == 0 and service.last_import_date(conn) is None


def test_a_bad_line_rolls_the_whole_file_back(client, data):
    bad = synth.account_csv(synth.CHECKING_CSV + [("99/99/2026", "X", "-1,00", "", "", "")])
    r = send(client, "x.csv", bad.encode("latin-1"), profile="credit-mutuel-account", account="main")
    assert r.status_code == 400 and "ligne 6" in r.text and count(data) == 0


def test_large_bodies_are_refused(client, data):
    assert send(client, "x.ofx", b"x" * (pages.MAX_FILE_BYTES + 1)).status_code == 413
    assert send(client, "x.ofx", b"x" * (pages.MAX_FILE_BYTES + 100_000)).status_code == 413
    chunked = client.post("/import", content=iter([b"x"]), headers={"content-type": "text/plain"})
    assert chunked.status_code == 413


def test_cross_site_upload_is_refused(client, data):
    r = client.post("/import", files={"file": ("x.ofx", ofx_bytes())}, headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403


def test_ledger_and_request_text_is_escaped(client, data):
    evil = '"><script>alert(1)</script>'
    content = synth.account_csv([("05/01/2026", evil.replace(";", ""), "-1,00", "<b>c</b>", "", "1,00")])
    r = send(client, "x.csv", content.encode("latin-1"), profile="credit-mutuel-account", account="<i>a")
    assert r.status_code == 200
    for text in (r.text, client.get("/").text, client.get("/transactions", params={"q": evil}).text,
                 client.get("/transactions", params={"account": evil, "since": evil, "page": evil}).text,
                 client.get("/transactions").text):
        assert "<script>" not in text and "<i>a" not in text and "<b>c" not in text


def test_pagination_keeps_filters(client, data):
    rows = [("05/01/2026", f"ACHAT {i}", "-1,00", "Divers", "", "") for i in range(120)]
    send(client, "x.csv", synth.account_csv(rows).encode("latin-1"), profile="credit-mutuel-account", account="main")
    first = client.get("/transactions", params={"q": "ACHAT"}).text
    assert "page 1 sur 3" in first and "q=ACHAT&amp;page=2" in first
    last = client.get("/transactions", params={"q": "ACHAT", "page": "99"}).text
    assert "page 3 sur 3" in last and len(re.findall('<tr><td', last)) == 20


def test_like_wildcards_are_literal(client, data):
    send(client, "x.ofx", ofx_bytes())
    assert "0 opérations" in client.get("/transactions", params={"q": "%"}).text


def test_export_reminder(client, data, monkeypatch):
    send(client, "x.ofx", ofx_bytes())
    assert "export-reminder.ics" not in client.get("/").text
    conn = connect(data / "finance.sqlite")
    conn.execute("UPDATE imports SET imported_at = datetime('now', '-10 days')")
    conn.commit()
    assert "export-reminder.ics" not in client.get("/").text
    monkeypatch.setenv("EXPORT_REMINDER_DAYS", "7")
    assert "il y a 10 jours" in client.get("/").text
    r = client.get("/export-reminder.ics")
    assert r.headers["content-type"].startswith("text/calendar") and "RRULE:FREQ=MONTHLY" in r.text


@pytest.mark.parametrize("value", ["", "abc", "0", "-3"])
def test_invalid_threshold_falls_back(monkeypatch, value):
    monkeypatch.setenv("EXPORT_REMINDER_DAYS", value)
    assert pages.reminder_days() == 35


def test_calendar_start_exists_every_month():
    text = pages.reminder_calendar(date(2026, 12, 31), datetime(2026, 12, 31))
    assert "DTSTART;VALUE=DATE:20270128" in text


def test_closing_balance_ignores_row_order(conn):
    conn.execute("INSERT INTO accounts (label, kind) VALUES ('a', 'checking'), ('b', 'checking')")
    insert = "INSERT INTO transactions (account_id, date, label, amount_cents, balance_cents) VALUES (?, ?, 'x', ?, ?)"
    # a: 100 -> 90 -> 120, stored in no particular order; b: two chains, ambiguous
    for row in [(1, "2026-01-02", 30, 120), (1, "2026-01-02", -10, 90), (1, "2026-01-01", 100, 100),
                (2, "2026-01-02", 1, 5), (2, "2026-01-02", 1, 50)]:
        conn.execute(insert, row)
    assert service.account_balances(conn) == {"a": (120, "2026-01-02")}


def test_monthly_spending_skips_internal_and_income(client, data):
    send(client, "x.csv", csv_bytes(), profile="credit-mutuel-account", account="main")
    conn = connect(data / "finance.sqlite")
    months = service.monthly_spending(conn, 6)
    assert [m for m, _ in months] == ["2025-08", "2025-09", "2025-10", "2025-11", "2025-12", "2026-01"]
    assert months[-1][1] == {"Loisirs": 999, "Logement": 4530}
    assert service.category_ranking(conn) == (["Logement", "Loisirs"], {"Revenus"})


def test_empty_ledger_has_no_chart(client, data):
    assert "<svg" not in client.get("/").text


def test_categories_beyond_the_hues_are_grouped(client, data):
    rows = [("05/01/2026", f"ACHAT {i}", f"-{20 - i},00", f"Cat{i}", "", "") for i in range(10)]
    send(client, "x.csv", synth.account_csv(rows).encode("latin-1"), profile="credit-mutuel-account", account="main")
    home = client.get("/").text
    assert "Cat0" in home and 'aria-hidden="true"></span>Cat9' not in home and "dot c8" in home and "Autres" in home
    assert 'class="dot c0"' in client.get("/transactions", params={"category": "Cat9"}).text
    # a filter does not repaint a category
    assert 'class="dot c2"' in client.get("/transactions", params={"category": "Cat1"}).text


def test_pages_obey_the_content_security_policy(client, data):
    send(client, "x.ofx", ofx_bytes(), account="main")
    for path in ("/", "/transactions", "/import"):
        text = client.get(path).text
        assert "style=" not in text and "<style" not in text
        assert text.count("<script") == text.count('<script src="/static/')  # no inline script


def test_favicon_is_public_and_linked(data):
    anonymous = TestClient(app, base_url="https://testserver")
    assert 'href="/static/favicon.svg?v=' in anonymous.get("/signin").text
    r = anonymous.get("/static/favicon.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")


@pytest.mark.parametrize("text", ["line 3: invalid date or amount for profile x", "2 balance discontinuities (partial export or missing operations)",
                                  "CSV does not match profile x: 2 expected column(s) missing"])
def test_reader_messages_are_translated(text):
    assert french.message(text, "?") != "?"


def first_id(data, text):
    return service.list_transactions(connect(data / "finance.sqlite"), text=text)[0]["id"]


def test_set_a_category_by_hand_and_keep_it(client, data):
    send(client, "x.ofx", ofx_bytes(), account="main")
    tx = first_id(data, "STREAMING")
    assert f'href="/transactions/{tx}?back=' in client.get("/transactions").text
    assert "STREAMING" in client.get(f"/transactions/{tx}").text
    r = client.post(f"/transactions/{tx}", data={"category": " Divertissement ", "back": "q=STREAMING&page=1"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/transactions?q=STREAMING&page=1"
    send(client, "x.csv", csv_bytes(), profile="credit-mutuel-account", account="main")
    saved = service.get_transaction(connect(data / "finance.sqlite"), tx)
    assert (saved["category"], saved["category_source"]) == ("Divertissement", "manuel")
    listing = client.get("/transactions", params={"category": service.NO_CATEGORY}).text
    assert "STREAMING" not in listing and "SUPERMARCHE" in listing


def test_same_label_spares_manual_choices(client, data):
    rows = [(f"0{i}/01/2026", "ACHAT REPETE", f"-{i},00", "", "", "") for i in range(1, 4)]
    send(client, "x.csv", synth.account_csv(rows).encode("latin-1"), profile="credit-mutuel-account", account="main")
    conn = connect(data / "finance.sqlite")
    first, second, third = [t["id"] for t in service.list_transactions(conn)]
    service.set_category(conn, first, "Choisie")
    assert "aux 1 autres" in client.get(f"/transactions/{second}").text
    client.post(f"/transactions/{second}", data={"category": "Courses", "same_label": "1"})
    assert [service.get_transaction(conn, i)["category"] for i in (first, second, third)] == ["Choisie", "Courses", "Courses"]


@pytest.mark.parametrize("fields", [{}, {"category": "  "}, {"category": "x" * 61}, {"category": "(none)"},
                                    {"category": "a", "subcategory": "b\x07"}])
def test_bad_category_is_refused(client, data, fields):
    send(client, "x.ofx", ofx_bytes())
    tx = first_id(data, "STREAMING")
    assert client.post(f"/transactions/{tx}", data=fields).status_code == 400
    assert service.get_transaction(connect(data / "finance.sqlite"), tx)["category"] is None


@pytest.mark.parametrize("back", ["https://evil.example/", "//evil.example", "next=//evil.example&q=a\r\nX: y"])
def test_return_address_stays_on_the_list(client, data, back):
    send(client, "x.ofx", ofx_bytes())
    tx = first_id(data, "STREAMING")
    r = client.post(f"/transactions/{tx}", data={"category": "a", "back": back}, follow_redirects=False)
    target = r.headers["location"]
    assert target.startswith("/transactions?") and "evil" not in target and "\n" not in target


def test_category_pages_are_closed_and_escaped(client, data):
    send(client, "x.ofx", ofx_bytes())
    tx = first_id(data, "STREAMING")
    anonymous = TestClient(app, base_url="https://testserver")
    assert anonymous.get(f"/transactions/{tx}").status_code == 401
    assert anonymous.post(f"/transactions/{tx}", data={"category": "a"}).status_code == 401
    assert client.get("/transactions/999999").status_code == 404
    assert client.post("/transactions/999999", data={"category": "a"}).status_code == 404
    client.post(f"/transactions/{tx}", data={"category": '"><script>x</script>'})
    for path in ("/", "/transactions", f"/transactions/{tx}"):
        assert "<script>x" not in client.get(path).text


def test_header_shows_the_icon_instead_of_the_name(client, data):
    header = client.get("/").text.split("<header>")[1].split("</header>")[0]
    assert 'src="/static/favicon.svg?v=' in header and 'alt="personal-finance"' in header and "<strong>" not in header


def test_filters_apply_on_choice_with_a_button_as_fallback(client, data):
    text = client.get("/transactions").text
    assert f'<script src="/static/filters.js?v={layout.VERSION}" defer></script>' in text and ">Filtrer</button>" in text
    assert f'href="/static/site.css?v={layout.VERSION}"' in text
    assert client.get("/static/filters.js").status_code == 200


def test_the_category_is_picked_from_a_list(client, data):
    send(client, "x.csv", csv_bytes(), profile="credit-mutuel-account", account="main")
    tx = first_id(data, "STREAMING")
    form = client.get(f"/transactions/{tx}").text
    assert '<optgroup label="Logement">' in form and '<optgroup label="Revenus">' in form
    assert 'value="[&quot;Loisirs&quot;, &quot;Abonnements&quot;]" selected' in form
    client.post(f"/transactions/{tx}", data={"choice": '["Logement", "Energie"]'})
    saved = lambda: service.get_transaction(connect(data / "finance.sqlite"), tx)
    assert (saved()["category"], saved()["subcategory"]) == ("Logement", "Energie")
    client.post(f"/transactions/{tx}", data={"choice": '["Logement", ""]', "subcategory": "Eau"})
    assert (saved()["category"], saved()["subcategory"]) == ("Logement", "Eau")
    client.post(f"/transactions/{tx}", data={"choice": '["Logement", ""]', "category": "Neuve"})
    assert (saved()["category"], saved()["subcategory"]) == ("Neuve", None)


@pytest.mark.parametrize("choice", ["", "x", "[1, 2]", '["a"]', '{"a": 1}', "[" * 400, '["(none)", ""]'])
def test_a_forged_choice_is_refused(client, data, choice):
    send(client, "x.ofx", ofx_bytes())
    tx = first_id(data, "STREAMING")
    assert client.post(f"/transactions/{tx}", data={"choice": choice}).status_code == 400


def test_tabs_ask_one_question_each(client):
    header = client.get("/").text.split("<header>")[1].split("</header>")[0]
    names = ["Accueil", "Opérations", "À venir", "Évolution", "Conseils", "Vérifications", "Impôts", "Réglages"]
    assert [header.index(f">{name}</a>") for name in names] == sorted(header.index(f">{name}</a>") for name in names)
    for path in ("/history", "/settings"):
        assert client.get(path).status_code == 200
    for old, new in (("/data", "/settings"), ("/profile", "/settings#profile")):
        assert client.get(old, follow_redirects=False).headers["location"] == new
