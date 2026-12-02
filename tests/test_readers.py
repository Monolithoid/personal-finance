import pytest

from personal_finance.models import CARD, CHECKING
from personal_finance.readers.csv_profile import check_balance_chain, list_profiles, load_profile, read_csv
from personal_finance.readers.ofx import read_ofx

import synth


def test_ofx_reader_splits_statements(tmp_path):
    f = synth.write(tmp_path / "a.ofx", synth.ofx(synth.CHECKING_OFX, {synth.CARD: synth.CARD_OFX}), "cp1252")
    accounts = read_ofx(f)
    assert [a.kind for a in accounts] == [CHECKING, CARD]
    assert accounts[0].ref == "ACCT0000001" and accounts[1].ref == synth.CARD
    first = accounts[0].transactions[0]
    assert (first.date, first.amount_cents, first.fitid) == ("2026-01-05", 150000, "F000000001")
    assert accounts[0].transactions[1].amount_cents == -4530


def test_ofx_accents_cp1252(tmp_path):
    text = synth.ofx([("20260105", "-3.50", "F1", "CAFÉ DU COIN")])
    accounts = read_ofx(synth.write(tmp_path / "a.ofx", text, "cp1252"))
    assert accounts[0].transactions[0].label == "CAFÉ DU COIN"


def test_csv_account_profile(tmp_path):
    f = synth.write(tmp_path / "a.csv", synth.account_csv(synth.CHECKING_CSV), "latin-1")
    [acc] = read_csv(f, load_profile("credit-mutuel-account"))
    assert acc.kind == CHECKING and acc.ref is None
    t = acc.transactions[0]
    assert (t.date, t.amount_cents, t.category, t.subcategory, t.balance_cents) == (
        "2026-01-12", -999, "Loisirs", "Abonnements", 132471,
    )
    assert acc.transactions[-1].amount_cents == 150000  # credit column, positive


def test_csv_card_split_by_card(tmp_path):
    rows = synth.CARD_CSV + [("04/01/2026", "AUTRE", "-1,00", "XXXXXXXXXXXX0002", "Loisirs", "Sorties")]
    f = synth.write(tmp_path / "c.csv", synth.card_csv(rows), "latin-1")
    accs = read_csv(f, load_profile("credit-mutuel-card"))
    assert sorted(a.ref for a in accs) == [synth.CARD, "XXXXXXXXXXXX0002"]
    assert all(a.kind == CARD for a in accs)


def test_csv_wrong_layout_is_rejected(tmp_path):
    f = synth.write(tmp_path / "x.csv", "foo;bar\r\n1;2\r\n", "latin-1")
    with pytest.raises(ValueError):
        read_csv(f, load_profile("credit-mutuel-account"))


def test_balance_chain_ok_and_broken(tmp_path):
    f = synth.write(tmp_path / "a.csv", synth.account_csv(synth.CHECKING_CSV), "latin-1")
    [acc] = read_csv(f, load_profile("credit-mutuel-account"))
    assert check_balance_chain(acc.transactions) == []
    assert check_balance_chain(acc.transactions[::-1]) == []  # oldest-first files too
    broken = synth.CHECKING_CSV[:]
    broken[1] = ("10/01/2026", "RELEVE CARTE", "-120,00", "Hors budget", "x", "9999,00")
    f2 = synth.write(tmp_path / "b.csv", synth.account_csv(broken), "latin-1")
    [acc2] = read_csv(f2, load_profile("credit-mutuel-account"))
    assert check_balance_chain(acc2.transactions)


def test_profiles_listed_and_unknown_rejected():
    assert {"credit-mutuel-account", "credit-mutuel-card"} <= set(list_profiles())
    with pytest.raises(ValueError):
        load_profile("nope")


def test_csv_missing_amount_columns_is_rejected(tmp_path):
    f = synth.write(tmp_path / "x.csv", "Date;Libellé;Montant\r\n05/01/2026;X;-1,00\r\n", "latin-1")
    with pytest.raises(ValueError, match="missing"):
        read_csv(f, load_profile("credit-mutuel-account"))


def test_csv_bad_row_error_does_not_echo_cell_content(tmp_path):
    rows = synth.account_csv(synth.CHECKING_CSV) + "Compte 12345678901;;;;;;;;;;;\r\n"
    f = synth.write(tmp_path / "x.csv", rows, "latin-1")
    with pytest.raises(ValueError) as err:
        read_csv(f, load_profile("credit-mutuel-account"))
    assert "12345678901" not in str(err.value) and "line" in str(err.value)


def test_csv_short_row_does_not_crash(tmp_path):
    text = synth.account_csv(synth.CHECKING_CSV) + "05/01/2026;05/01/2026;05/01/2026;LIGNE COURTE\r\n"
    f = synth.write(tmp_path / "x.csv", text, "latin-1")
    [acc] = read_csv(f, load_profile("credit-mutuel-account"))
    assert acc.transactions[-1].amount_cents == 0 and acc.transactions[-1].balance_cents is None


def test_ofx_odd_charset_header_and_comma_amount(tmp_path):
    text = synth.ofx([("20260105", "-45,30", "F1", "CAFE")]).replace("CHARSET:1252", "CHARSET:ISO-8859-1")
    [acc] = read_ofx(synth.write(tmp_path / "a.ofx", text, "latin-1"))
    assert acc.transactions[0].amount_cents == -4530


def test_ofx_invalid_date_is_rejected(tmp_path):
    text = synth.ofx([("20261399", "-1.00", "F1", "X")])
    with pytest.raises(ValueError):
        read_ofx(synth.write(tmp_path / "a.ofx", text, "cp1252"))
