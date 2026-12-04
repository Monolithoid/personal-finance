import sqlite3

import pytest

from personal_finance import backup, service
from personal_finance.store import connect

import synth
from test_pages import client, data, ofx_bytes, send  # noqa: F401 - fixtures and helpers


def restore(client, content, confirm="1"):
    return client.post("/backup/restore", files={"file": ("x.sqlite", content)}, data={"confirm": confirm})


def total(data):
    return service.count_transactions(connect(data / "finance.sqlite"))


def test_download_then_restore(client, data):
    send(client, "x.ofx", ofx_bytes())
    saved = client.get("/backup/download")
    assert saved.content.startswith(backup.MAGIC) and "attachment" in saved.headers["content-disposition"]
    conn = connect(data / "finance.sqlite")
    service.set_profile(conn, "after the backup")
    conn.execute("DELETE FROM transactions")
    conn.commit()
    assert "restaurée" in restore(client, saved.content).text
    assert total(data) == 6 and service.get_profile(connect(data / "finance.sqlite")) == ""
    assert service.get_profile(connect(data / backup.PREVIOUS)) == "after the backup"


def other_database(tmp_path, script):
    path = tmp_path / "other.sqlite"
    other = sqlite3.connect(path)
    other.executescript(script)
    other.close()
    return path.read_bytes()


@pytest.mark.parametrize("content", [b"", b"nonsense", backup.MAGIC + b"broken" * 100])
def test_anything_else_is_refused(client, data, content):
    send(client, "x.ofx", ofx_bytes())
    assert restore(client, content).status_code == 400
    assert total(data) == 6


@pytest.mark.parametrize("script", [
    "CREATE TABLE other (x);",
    "CREATE TABLE accounts (x); CREATE TABLE transactions (x); CREATE TABLE imports (x);",
])
def test_other_databases_are_refused(client, data, tmp_path, script):
    send(client, "x.ofx", ofx_bytes())
    assert restore(client, other_database(tmp_path, script)).status_code == 400
    assert total(data) == 6


def test_a_trigger_is_refused(client, data, tmp_path):
    send(client, "x.ofx", ofx_bytes())
    path = tmp_path / "t.sqlite"
    path.write_bytes(client.get("/backup/download").content)
    other = sqlite3.connect(path)
    other.executescript("CREATE TRIGGER t AFTER INSERT ON imports BEGIN DELETE FROM transactions; END;")
    other.close()
    assert restore(client, path.read_bytes()).status_code == 400


def test_restore_needs_confirmation_and_a_session(client, data):
    send(client, "x.ofx", ofx_bytes())
    assert restore(client, client.get("/backup/download").content, confirm="").status_code == 400
    client.cookies.clear()
    assert client.get("/backup/download").status_code == 401
    assert restore(client, b"x").status_code == 401


def test_a_bank_added_in_the_data_folder(data, conn, tmp_path):
    (data / "profiles").mkdir()
    (data / "profiles" / "other-bank.json").write_text(
        '{"name": "other-bank", "title": "Autre banque", "encoding": "utf-8", "delimiter": ",",'
        ' "date_format": "%Y-%m-%d", "columns": {"date": "d", "label": "l", "debit": "o", "credit": "i"},'
        ' "settlement_label_prefixes": ["CARD BILL"]}'
    )
    (data / "profiles" / "broken.json").write_text("{")
    entries = [("20260105", "-10.00", "F1", "CARD BILL EXAMPLE")]
    result = service.import_file(conn, synth.write(tmp_path / "a.ofx", synth.ofx(entries), "cp1252"))
    assert result.internal == 1
