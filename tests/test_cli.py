import pytest

from personal_finance.cli import main

import synth


def test_cli_requires_data_dir(monkeypatch, capsys):
    monkeypatch.delenv("PERSONAL_FINANCE_DATA", raising=False)
    assert main(["accounts"]) == 1
    assert "PERSONAL_FINANCE_DATA" in capsys.readouterr().err


def test_cli_end_to_end_never_prints_bank_references(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path / "data"))
    f = synth.write(tmp_path / "a.ofx", synth.ofx(synth.CHECKING_OFX, {synth.CARD: synth.CARD_OFX}), "cp1252")
    assert main(["import", str(f), "--account", "main"]) == 0
    assert main(["accounts"]) == 0
    assert main(["list", "--limit", "3"]) == 0
    assert main(["summary", "--by", "month"]) == 0
    out = capsys.readouterr().out
    assert "inserted 6" in out
    assert "ACCT0000001" not in out and synth.CARD not in out
    assert (tmp_path / "data" / "finance.sqlite").exists()


def test_cli_csv_without_account_fails_cleanly(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path / "data"))
    f = synth.write(tmp_path / "a.csv", synth.account_csv(synth.CHECKING_CSV), "latin-1")
    assert main(["import", str(f)]) == 1
    assert "account label" in capsys.readouterr().err


def test_cli_refuses_data_dir_inside_a_git_repository(monkeypatch, tmp_path, capsys):
    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path / "data"))
    assert main(["accounts"]) == 1
    assert "outside any git repository" in capsys.readouterr().err


def test_cli_missing_file_prints_no_path_or_traceback(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path / "data"))
    assert main(["import", str(tmp_path / "00099999999.ofx")]) == 1
    err = capsys.readouterr().err
    assert "00099999999" not in err and "Traceback" not in err
