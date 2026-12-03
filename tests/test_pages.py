import re
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from personal_finance import service
from personal_finance.store import connect
from personal_finance.web import auth, pages
from personal_finance.web.app import app

import synth

OWNER = "owner@gmail.com"


@pytest.fixture
def data(monkeypatch, tmp_path):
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


def send(client, name, content, **fields):
    return client.post("/import", files={"file": (name, content)}, data=fields)


def ofx_bytes():
    return synth.ofx(synth.CHECKING_OFX, {synth.CARD: synth.CARD_OFX}).encode("cp1252")


def csv_bytes():
    return synth.account_csv(synth.CHECKING_CSV).encode("latin-1")


def count(data):
    return service.count_transactions(connect(data / "finance.sqlite"))


@pytest.mark.parametrize("path", ["/", "/transactions", "/import"])
def test_visitors_are_sent_to_sign_in(data, path):
    r = TestClient(app).get(path, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/signin"


def test_visitors_cannot_import_or_download(data):
    anonymous = TestClient(app)
    assert send(anonymous, "x.ofx", ofx_bytes()).status_code == 401
    assert anonymous.get("/export-reminder.ics").status_code == 401
    assert not (data / "finance.sqlite").exists()


def test_import_then_browse(client, data):
    assert "Nothing imported yet" in client.get("/").text
    r = send(client, "x.ofx", ofx_bytes(), account="main")
    assert r.status_code == 200 and "6 new" in r.text
    r = send(client, "x.csv", csv_bytes(), profile="credit-mutuel-account", account="main")
    assert "0 new, 4 already known" in r.text
    home = client.get("/").text
    assert "main" in home and "1324.71" in home.replace(",", ".").replace(" ", "").replace(" ", "")
    listing = client.get("/transactions", params={"q": "streaming"}).text
    assert "1 operations, page 1 of 1" in listing and "BOULANGERIE" not in listing
    for text in (home, client.get("/transactions").text, r.text):
        assert "ACCT0000001" not in text and synth.CARD not in text


def test_uploaded_file_name_is_not_shown_or_stored(client, data):
    r = send(client, "secretname123.ofx", ofx_bytes(), account="main")
    assert "secretname123" not in r.text
    assert b"secretname123" not in (data / "finance.sqlite").read_bytes()


@pytest.mark.parametrize(
    "name, fields, reason",
    [
        ("x.txt", {}, "only .ofx and .csv"),
        ("x.csv", {"account": "main"}, "choose the CSV layout"),
        ("x.csv", {"profile": "/etc/passwd.json", "account": "main"}, "choose the CSV layout"),
        ("x.csv", {"profile": "credit-mutuel-account"}, "needs an account name"),
        ("x.ofx", {"account": "a" * 41}, "at most 40"),
        ("x.csv", {"profile": "credit-mutuel-account", "account": "main"}, "does not match"),
        ("x.ofx", {}, "no operation found"),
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
    assert r.status_code == 400 and "no operation found" in r.text
    conn = connect(data / "finance.sqlite")
    assert service.list_accounts(conn) == [] and service.last_import_date(conn) is None


def test_a_bad_line_rolls_the_whole_file_back(client, data):
    bad = synth.account_csv(synth.CHECKING_CSV + [("99/99/2026", "X", "-1,00", "", "", "")])
    r = send(client, "x.csv", bad.encode("latin-1"), profile="credit-mutuel-account", account="main")
    assert r.status_code == 400 and "line 6" in r.text and count(data) == 0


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
    assert "page 1 of 3" in first and "q=ACHAT&amp;page=2" in first
    last = client.get("/transactions", params={"q": "ACHAT", "page": "99"}).text
    assert "page 3 of 3" in last and len(re.findall("<tr><td>", last)) == 20


def test_like_wildcards_are_literal(client, data):
    send(client, "x.ofx", ofx_bytes())
    assert "0 operations" in client.get("/transactions", params={"q": "%"}).text


def test_export_reminder(client, data, monkeypatch):
    send(client, "x.ofx", ofx_bytes())
    assert "export-reminder.ics" not in client.get("/").text
    conn = connect(data / "finance.sqlite")
    conn.execute("UPDATE imports SET imported_at = datetime('now', '-10 days')")
    conn.commit()
    assert "export-reminder.ics" not in client.get("/").text
    monkeypatch.setenv("EXPORT_REMINDER_DAYS", "7")
    assert "10 days ago" in client.get("/").text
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
