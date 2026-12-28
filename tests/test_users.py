"""Each person only ever sees their own data."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from personal_finance import guests, quota, service
from personal_finance.store import NOBODY, connect, scoped
from personal_finance.web import auth, french, pages
from personal_finance.web.app import app

import synth

OWNER, GUEST, OTHER = "owner@gmail.com", "guest@gmail.com", "other@gmail.com"


@pytest.fixture(autouse=True)
def data(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", OWNER)
    guests.add_guest(" Guest@gmail.com ")
    guests.add_guest(OTHER)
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


def test_the_owner_lets_guests_in_and_out():
    owner, new = client(OWNER), "new@gmail.com"
    assert client(new).get("/").status_code == 303
    assert owner.post("/admin/add", data={"email": " New@gmail.com "}).status_code == 303
    guest = client(new)
    assert guest.get("/").status_code == 200 and new in owner.get("/admin").text
    assert owner.post("/admin/remove", data={"email": new}).status_code == 303
    assert guest.get("/").status_code == 303


def test_a_guest_cannot_administer():
    guest = client(GUEST)
    assert guest.get("/admin").status_code == 403
    assert guest.post("/admin/add", data={"email": "friend@gmail.com"}).status_code == 403
    assert guest.post("/admin/remove", data={"email": OTHER}).status_code == 403
    assert guests.list_guests() == [GUEST, OTHER]
    assert 'href="/admin"' not in guest.get("/").text
    assert 'href="/admin"' in client(OWNER).get("/").text


def test_the_guest_list_is_private_and_fails_closed(data):
    assert (data / "guests.json").stat().st_mode & 0o777 == 0o600
    (data / "guests.json").write_text("not json")
    assert client(GUEST).get("/").status_code == 303
    assert client(OWNER).get("/").status_code == 200


@pytest.mark.parametrize("email", ["../x@gmail.com", "a/b@gmail.com", "..@gmail.com", "nobody", ""])
def test_an_address_cannot_name_another_folder(email):
    with pytest.raises(ValueError):
        guests.add_guest(email)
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
    assert "administre ce site" in client(GUEST).get("/").text
    assert "administre ce site" not in client(OWNER).get("/").text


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
    assert owner.post("/accounts/rename", data={"account": account["label"], "name": account["label"], "bank": "Ma banque"}).status_code == 303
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
    assert 'accept=".csv"' not in owner.get("/settings").text
    owner.post("/import", files={"file": ("x.ofx", synth.ofx(synth.CHECKING_OFX).encode("cp1252"))},
               data={"account": "main"})
    assert 'accept=".csv"' in owner.get("/settings").text
    assert send_csv().status_code == 200
    assert count(data) == len(synth.CHECKING_OFX)


def test_an_empty_balance_is_not_zero(data):
    upload(client(OWNER), statement(balance=""))
    assert service.account_balances(connect(data / "finance.sqlite")) == {}


def test_no_account_is_chosen_for_a_csv(data):
    owner = client(OWNER)
    upload(owner)
    assert '<select name="account" required aria-label="Compte"><option value="">choisir…</option>' in owner.get("/settings").text


@pytest.mark.parametrize("content", ['["guest@gmail.com",]', '{"a": 1}'])
def test_an_unreadable_guest_list_is_not_overwritten(data, content):
    (data / "guests.json").write_text(content)
    owner = client(OWNER)
    for path in ("/admin/add", "/admin/remove"):
        r = owner.post(path, data={"email": "new@gmail.com"})
        assert r.status_code == 500 and "illisible" in r.text
    assert (data / "guests.json").read_text() == content


def delete(c, confirm):
    return c.post("/profile/delete", data={"confirm": confirm})


def test_a_guest_deletes_their_account_and_nothing_else(data):
    for email in (OWNER, GUEST, OTHER):
        upload(client(email))
    quota.set_limit(GUEST, 3)
    quota.set_limit(OTHER, 4)
    guest = client(GUEST)
    assert "Supprimer mon compte" in guest.get("/settings").text
    r = delete(guest, " Guest@gmail.com ")
    assert r.status_code == 303 and r.headers["location"] == "/signin?deleted=1"
    assert "__Host-session" in r.headers["set-cookie"]
    assert not (data / "users" / GUEST).exists()
    assert guests.list_guests() == [OTHER] and GUEST not in (data / "quota.json").read_text()
    assert client(GUEST).get("/").status_code == 303
    assert not (data / "users" / GUEST).exists()
    assert count(data) == count(data / "users" / OTHER) == len(synth.CHECKING_OFX)
    assert quota.get(OTHER).limit == 4


@pytest.mark.parametrize("confirm", ["", "SUPPRIMER", OTHER])
def test_a_wrong_confirmation_deletes_nothing(data, confirm):
    guest = client(GUEST)
    upload(guest)
    assert delete(guest, confirm).status_code == 400
    assert count(data / "users" / GUEST) == len(synth.CHECKING_OFX) and GUEST in guests.list_guests()


def test_the_owner_account_cannot_be_deleted(data):
    owner = client(OWNER)
    upload(owner)
    assert "Supprimer mon compte" not in owner.get("/settings").text
    assert delete(owner, OWNER).status_code == 403
    assert count(data) == len(synth.CHECKING_OFX)


def test_the_owner_follows_the_use_of_the_site(data):
    owner = client(OWNER)

    def row(email):
        return owner.get("/admin").text.split(f'<th scope="row">{email}')[1].split("<details")[0]

    assert "<td>Non</td>" in row(GUEST) and "—" in row(GUEST)
    assert not (data / "users" / GUEST).exists()
    guest = client(GUEST)
    guest.get("/")
    assert "<td>Non</td>" in row(GUEST)
    upload(guest)
    quota.count(GUEST)
    assert "<td>Oui</td>" in row(GUEST) and french.day(date.today().isoformat()) in row(GUEST)
    assert '<td class="amount">1 / 10</td><td class="amount">1</td>' in row(GUEST)
    assert "<td>Non</td>" in row(OTHER) and "—" in row(OTHER)


def test_unreadable_counters_do_not_close_the_site_to_a_guest(data):
    (data / "quota.json").write_text("broken")
    assert client(GUEST).get("/").status_code == 200
    assert (data / "quota.json").read_text() == "broken"
