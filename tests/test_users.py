"""Each person only ever sees their own data."""

import pytest
from fastapi.testclient import TestClient

from personal_finance import service
from personal_finance.store import NOBODY, connect, scoped
from personal_finance.web import auth, pages
from personal_finance.web.app import app

import synth

OWNER, GUEST, OTHER = "owner@gmail.com", "guest@gmail.com", "other@gmail.com"


@pytest.fixture(autouse=True)
def data(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", OWNER)
    monkeypatch.setenv("GUEST_EMAILS", f" Guest@gmail.com ,{OTHER}")
    return tmp_path


def client(email):
    c = TestClient(app, base_url="https://testserver", follow_redirects=False)
    c.cookies.set(auth.SESSION_COOKIE, auth._signer("session").sign(email).decode())
    return c


def upload(c, text=None):
    text = text or synth.ofx(synth.CHECKING_OFX)
    return c.post("/import", files={"file": ("x.ofx", text.encode("cp1252"))})


def count(folder):
    return service.count_transactions(connect(folder / "finance.sqlite"))


def test_an_import_stays_with_its_author(data):
    assert upload(client(GUEST)).status_code == 200
    assert count(data / "users" / GUEST) == len(synth.CHECKING_OFX)
    assert not (data / "finance.sqlite").exists()
    assert (data / "users" / GUEST).stat().st_mode & 0o777 == 0o700
    for email in (OWNER, OTHER):
        assert "STREAMING" not in client(email).get("/transactions").text
    assert "STREAMING" in client(GUEST).get("/transactions").text


def test_backup_and_restore_stay_with_their_author(data):
    upload(client(OWNER))
    empty = client(GUEST).get("/backup/download").content
    r = client(GUEST).post("/backup/restore", files={"file": ("b.sqlite", empty)}, data={"confirm": "1"})
    assert r.status_code == 200
    assert count(data) == len(synth.CHECKING_OFX)
    assert (data / "users" / GUEST / "before-restore.sqlite").exists()
    assert not (data / "before-restore.sqlite").exists()


def test_a_removed_guest_is_out(monkeypatch):
    guest = client(GUEST)
    assert guest.get("/").status_code == 200
    monkeypatch.setenv("GUEST_EMAILS", OTHER)
    assert guest.get("/").status_code == 303


@pytest.mark.parametrize("email", ["../x@gmail.com", "a/b@gmail.com", "..@gmail.com", "nobody", ""])
def test_an_address_cannot_name_another_folder(monkeypatch, email):
    monkeypatch.setenv("GUEST_EMAILS", email)
    assert auth.scope_of(email) is None


def test_no_data_is_open_to_nobody():
    with scoped(NOBODY), pytest.raises(RuntimeError):
        connect()


def test_one_person_asking_the_advisor_does_not_block_another():
    with scoped(f"users/{GUEST}"):
        assert pages._running.acquire(blocking=False)
    try:
        with scoped(f"users/{OTHER}"):
            assert pages._running.acquire(blocking=False)
            pages._running.release()
    finally:
        with scoped(f"users/{GUEST}"):
            pages._running.release()


def test_only_guests_are_warned_about_the_host():
    assert "héberge" in client(GUEST).get("/").text
    assert "héberge" not in client(OWNER).get("/").text


def statement(balance="250.10", on="20260115", org="Banque Exemple"):
    text = synth.ofx(synth.CHECKING_OFX)
    text = text.replace("<OFX>\r\n", f"<OFX>\r\n<FI>\r\n<ORG>{org}\r\n</FI>\r\n")
    return text.replace("</BANKTRANLIST>\r\n", f"</BANKTRANLIST>\r\n<LEDGERBAL>\r\n<BALAMT>{balance}\r\n<DTASOF>{on}\r\n</LEDGERBAL>\r\n", 1)


def test_ofx_gives_bank_and_balance_then_the_owner_may_rename_the_bank(data):
    owner = client(OWNER)
    assert upload(owner, statement()).status_code == 200
    conn = connect(data / "finance.sqlite")
    [account] = service.list_accounts(conn)
    assert account["bank"] == "Banque Exemple"
    assert service.account_balances(conn) == {account["label"]: (25010, "2026-01-15")}
    assert owner.post("/profile/bank", data={"account": account["label"], "bank": "Ma banque"}).status_code == 303
    upload(owner, statement(balance="300.00", on="20260120"))
    assert service.list_accounts(conn)[0]["bank"] == "Ma banque"
    assert service.account_balances(conn)[account["label"]] == (30000, "2026-01-20")


def test_a_balance_next_to_an_operation_wins_on_its_day(data):
    owner = client(OWNER)
    owner.post("/import", files={"file": ("x.ofx", synth.ofx(synth.CHECKING_OFX).encode("cp1252"))},
               data={"account": "main"})
    owner.post("/import", files={"file": ("x.csv", synth.account_csv(synth.CHECKING_CSV).encode("latin-1"))},
               data={"profile": "credit-mutuel-account", "account": "main"})
    upload(owner, statement(balance="1.00", on="20260112"))
    conn = connect(data / "finance.sqlite")
    assert service.account_balances(conn)["main"] == (132471, "2026-01-12")
    assert service.list_accounts(conn)[0]["bank"] == "Crédit Mutuel"


def test_a_csv_only_completes_an_account_imported_from_ofx(data):
    owner = client(OWNER)

    def send_csv():
        content = synth.account_csv(synth.CHECKING_CSV).encode("latin-1")
        return owner.post("/import", files={"file": ("x.csv", content)},
                          data={"profile": "credit-mutuel-account", "account": "main"})

    assert send_csv().status_code == 400
    assert count(data) == 0
    assert 'accept=".csv"' not in owner.get("/import").text
    owner.post("/import", files={"file": ("x.ofx", synth.ofx(synth.CHECKING_OFX).encode("cp1252"))},
               data={"account": "main"})
    assert 'accept=".csv"' in owner.get("/import").text
    assert send_csv().status_code == 200
    assert count(data) == len(synth.CHECKING_OFX)
