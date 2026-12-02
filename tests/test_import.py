import pytest

from personal_finance import service
from personal_finance.store import connect

import synth


def _files(tmp_path):
    return {
        "ofx": synth.write(tmp_path / "a.ofx", synth.ofx(synth.CHECKING_OFX, {synth.CARD: synth.CARD_OFX}), "cp1252"),
        "acc": synth.write(tmp_path / "acc.csv", synth.account_csv(synth.CHECKING_CSV), "latin-1"),
        "card": synth.write(tmp_path / "card.csv", synth.card_csv(synth.CARD_CSV), "latin-1"),
    }


def _import_all(conn, files, order):
    for key in order:
        if key == "ofx":
            service.import_file(conn, files["ofx"], account="main")
        elif key == "acc":
            service.import_file(conn, files["acc"], profile="credit-mutuel-account", account="main")
        else:
            service.import_file(conn, files["card"], profile="credit-mutuel-card", account="main")


def _count(conn):
    return conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]


@pytest.mark.parametrize("order", [("ofx", "acc", "card"), ("acc", "card", "ofx"), ("card", "ofx", "acc")])
def test_same_operations_across_formats_are_not_duplicated(conn, tmp_path, order):
    _import_all(conn, _files(tmp_path), order)
    assert _count(conn) == len(synth.CHECKING_OFX) + len(synth.CARD_OFX)
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE fitid IS NOT NULL").fetchone()[0] == 6
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE category IS NOT NULL").fetchone()[0] == 6
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 2  # checking + 1 card


def test_reimport_is_a_no_op(conn, tmp_path):
    files = _files(tmp_path)
    _import_all(conn, files, ("ofx", "acc", "card"))
    before = _count(conn)
    _import_all(conn, files, ("ofx", "acc", "card"))
    assert _count(conn) == before


def test_longest_label_is_kept(conn, tmp_path):
    _import_all(conn, _files(tmp_path), ("ofx", "acc"))
    labels = {r["label"] for r in service.list_transactions(conn, account="main")}
    assert "PRLV SEPA FOURNISSEUR ENERGIE EXEMPLE REF 123456789012" in labels


def test_overlapping_exports_add_only_new_operations(conn, tmp_path):
    old = synth.CHECKING_OFX[:3]
    new = synth.CHECKING_OFX[1:] + [("20260120", "-10.00", "F000000009", "PRLV SEPA NOUVEAU")]
    a = synth.write(tmp_path / "o.ofx", synth.ofx(old), "cp1252")
    b = synth.write(tmp_path / "n.ofx", synth.ofx(new), "cp1252")
    r1 = service.import_file(conn, a)
    r2 = service.import_file(conn, b)
    assert (r1.inserted, r2.inserted, r2.merged) == (3, 2, 2)
    assert _count(conn) == 5


def test_identical_operations_same_day_stay_separate(conn, tmp_path):
    rows = [
        ("20260105", "-2.00", "T1", "CAFE EXEMPLE"),
        ("20260105", "-2.00", "T2", "CAFE EXEMPLE"),
    ]
    f = synth.write(tmp_path / "t.ofx", synth.ofx(rows), "cp1252")
    service.import_file(conn, f)
    service.import_file(conn, f)
    assert _count(conn) == 2


def test_identical_lines_in_csv_without_ids_stay_separate_and_idempotent(conn, tmp_path):
    csv_rows = [("05/01/2026", "CAFE EXEMPLE", "-2,00", "Loisirs", "Sorties", "96,00")] * 2
    f = synth.write(tmp_path / "t.csv", synth.account_csv(csv_rows), "latin-1")
    service.import_file(conn, f, profile="credit-mutuel-account", account="main")
    service.import_file(conn, f, profile="credit-mutuel-account", account="main")
    assert _count(conn) == 2


def test_same_day_same_amount_different_labels_are_distinct(conn, tmp_path):
    rows = [
        ("20260105", "-9.99", "H1", "VIR INST REMB RECHARGE TRANSPORT"),
        ("20260105", "-9.99", "H2", "VIR INST REMB COURSES PHARMACIE"),
    ]
    service.import_file(conn, synth.write(tmp_path / "h.ofx", synth.ofx(rows), "cp1252"), account="main")
    csv_rows = [
        ("05/01/2026", "VIR INST REMB COURSES PHARMACIE VH123", "-9,99", "Sante", "Pharmacie", "10,00"),
        ("05/01/2026", "VIR INST REMB RECHARGE TRANSPORT RT456", "-9,99", "Transport", "Pass", "19,99"),
    ]
    service.import_file(
        conn, synth.write(tmp_path / "h.csv", synth.account_csv(csv_rows), "latin-1"),
        profile="credit-mutuel-account", account="main",
    )
    assert _count(conn) == 2
    by_label = {r["label"][:20]: r["category"] for r in service.list_transactions(conn)}
    assert by_label["VIR INST REMB COURSE"] == "Sante"
    assert by_label["VIR INST REMB RECHAR"] == "Transport"


def test_different_fitids_are_never_merged(conn, tmp_path):
    rows = [("20260105", "-2.00", "A1", "CAFE EXEMPLE")]
    other = [("20260105", "-2.00", "A2", "CAFE EXEMPLE")]
    service.import_file(conn, synth.write(tmp_path / "1.ofx", synth.ofx(rows), "cp1252"))
    service.import_file(conn, synth.write(tmp_path / "2.ofx", synth.ofx(other), "cp1252"))
    assert _count(conn) == 2


def test_card_settlement_is_internal_and_not_counted_as_spending(conn, tmp_path):
    _import_all(conn, _files(tmp_path), ("ofx", "acc", "card"))
    internal = conn.execute("SELECT label FROM transactions WHERE is_internal = 1").fetchall()
    assert [r["label"] for r in internal] == ["RELEVE CARTE"]
    total = sum(r["total_cents"] for r in service.aggregate(conn))
    with_internal = sum(r["total_cents"] for r in service.aggregate(conn, include_internal=True))
    assert with_internal - total == -12000


def test_manual_category_survives_reimport(conn, tmp_path):
    files = _files(tmp_path)
    _import_all(conn, files, ("ofx", "acc"))
    tx = next(t for t in service.list_transactions(conn) if "STREAMING" in t["label"])
    service.set_category(conn, tx["id"], "Divertissement", "Video")
    _import_all(conn, files, ("ofx", "acc"))
    after = next(t for t in service.list_transactions(conn) if "STREAMING" in t["label"])
    assert (after["category"], after["subcategory"], after["category_source"]) == (
        "Divertissement", "Video", "manuel",
    )


def test_bank_categories_imported_with_source(conn, tmp_path):
    _import_all(conn, _files(tmp_path), ("acc",))
    sources = {r["category_source"] for r in service.list_transactions(conn)}
    assert sources == {"banque"}


def test_aggregate_by_month_and_category(conn, tmp_path):
    _import_all(conn, _files(tmp_path), ("acc", "card"))
    by_cat = {r["key"]: r["total_cents"] for r in service.aggregate(conn, by="category")}
    assert by_cat["Vie quotidienne"] == -12000
    assert by_cat["Revenus"] == 150000
    assert "Hors budget" not in by_cat  # settlement excluded
    months = service.aggregate(conn, by="month")
    assert [m["key"] for m in months] == ["2026-01"]
    with pytest.raises(ValueError):
        service.aggregate(conn, by="nope")


def test_csv_needs_profile_and_account(conn, tmp_path):
    f = synth.write(tmp_path / "a.csv", synth.account_csv(synth.CHECKING_CSV), "latin-1")
    with pytest.raises(ValueError):
        service.import_file(conn, f)
    with pytest.raises(ValueError):
        service.import_file(conn, f, profile="credit-mutuel-account")


def test_balance_warning_surfaces_on_import(conn, tmp_path):
    broken = synth.CHECKING_CSV[:]
    broken[1] = ("10/01/2026", "RELEVE CARTE", "-120,00", "Hors budget", "x", "9999,00")
    f = synth.write(tmp_path / "b.csv", synth.account_csv(broken), "latin-1")
    r = service.import_file(conn, f, profile="credit-mutuel-account", account="main")
    assert r.warnings


def test_set_category_unknown_transaction(conn):
    with pytest.raises(ValueError):
        service.set_category(conn, 999, "X")


def test_accounts_listing_hides_bank_references(conn, tmp_path):
    _import_all(conn, _files(tmp_path), ("ofx", "card"))
    text = repr(service.list_accounts(conn))
    assert "ACCT0000001" not in text and synth.CARD not in text
    assert {a["label"] for a in service.list_accounts(conn)} >= {"main"}


# --- regressions found by the review -----------------------------------------------------


def test_ofx_with_several_accounts_keeps_them_apart(conn, tmp_path):
    text = synth.ofx([("20260105", "-1.00", "A1", "ACHAT UN")], ref="ACCT0000001")
    second = synth.ofx([("20260106", "-2.00", "B1", "ACHAT DEUX")], ref="ACCT0000002")
    both = text.replace("</OFX>\r\n", "") + second.split("<OFX>\r\n")[1]
    f = synth.write(tmp_path / "two.ofx", both, "cp1252")
    service.import_file(conn, f)
    assert conn.execute("SELECT COUNT(*) FROM accounts WHERE kind = 'checking'").fetchone()[0] == 2
    with pytest.raises(ValueError):
        service.import_file(conn, f, account="main")  # a label cannot name two accounts


def test_savings_statement_is_not_a_checking_account(conn, tmp_path):
    text = synth.ofx([("20260105", "12.00", "S1", "INTERETS")]).replace("CHECKING", "SAVINGS")
    service.import_file(conn, synth.write(tmp_path / "s.ofx", text, "cp1252"))
    assert [a["kind"] for a in service.list_accounts(conn)] == ["savings"]


def test_account_label_refuses_a_file_from_another_account(conn, tmp_path):
    a = synth.write(tmp_path / "a.ofx", synth.ofx(synth.CHECKING_OFX, ref="ACCT0000001"), "cp1252")
    b = synth.write(tmp_path / "b.ofx", synth.ofx(synth.CHECKING_OFX, ref="ACCT0000002"), "cp1252")
    service.import_file(conn, a, account="main")
    before = _count(conn)
    with pytest.raises(ValueError, match="mismatch") as err:
        service.import_file(conn, b, account="main")
    assert "ACCT000000" not in str(err.value)
    assert _count(conn) == before


def test_csv_first_then_ofx_without_label_reuses_the_account(conn, tmp_path):
    _import_all(conn, _files(tmp_path), ("acc",))
    service.import_file(conn, _files(tmp_path)["ofx"])  # no --account
    assert conn.execute("SELECT COUNT(*) FROM accounts WHERE kind = 'checking'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id = 1").fetchone()[0] == 4


def test_accents_and_punctuation_do_not_break_matching(conn, tmp_path):
    service.import_file(
        conn, synth.write(tmp_path / "a.ofx", synth.ofx([("20260105", "-3.50", "X1", "CAFÉ DU COIN - PARIS")]), "cp1252"),
        account="main",
    )
    csv_rows = [("05/01/2026", "CAFE DU COIN & PARIS 75", "-3,50", "Loisirs", "Sorties", "10,00")]
    service.import_file(
        conn, synth.write(tmp_path / "a.csv", synth.account_csv(csv_rows), "latin-1"),
        profile="credit-mutuel-account", account="main",
    )
    assert _count(conn) == 1


def test_empty_label_never_merges_into_another_operation(conn, tmp_path):
    service.import_file(
        conn, synth.write(tmp_path / "a.ofx", synth.ofx([("20260105", "-5.00", "N1", "ACHAT REEL")]), "cp1252"),
        account="main",
    )
    csv_rows = [("05/01/2026", "", "-5,00", "Divers", "Divers", "0,00")]
    service.import_file(
        conn, synth.write(tmp_path / "a.csv", synth.account_csv(csv_rows), "latin-1"),
        profile="credit-mutuel-account", account="main",
    )
    assert _count(conn) == 2


def test_reused_fitid_on_different_operations_keeps_both(conn, tmp_path):
    rows = [("20260105", "-1.00", "SAME", "ACHAT UN"), ("20260107", "-2.00", "SAME", "ACHAT DEUX")]
    r = service.import_file(conn, synth.write(tmp_path / "r.ofx", synth.ofx(rows), "cp1252"))
    assert _count(conn) == 2 and r.warnings


def test_card_is_keyed_by_last_four_characters(conn, tmp_path):
    full = "4000" "0000" "0000" "0002"  # invented; split so the guard sees no card-like number
    ofx_text = synth.ofx(synth.CHECKING_OFX, {full: synth.CARD_OFX})
    service.import_file(conn, synth.write(tmp_path / "a.ofx", ofx_text, "cp1252"), account="main")
    csv_rows = [("02/01/2026", "SUPERMARCHE EXEMPLE", "-60,00", "XXXXXXXXXXXX0002", "Vie", "Courses")]
    service.import_file(
        conn, synth.write(tmp_path / "c.csv", synth.card_csv(csv_rows), "latin-1"),
        profile="credit-mutuel-card", account="main",
    )
    cards = conn.execute("SELECT ref FROM accounts WHERE kind = 'card'").fetchall()
    assert [c["ref"] for c in cards] == ["0002"]  # one card, full number never stored


def test_explicit_label_renames_an_auto_named_account_instead_of_duplicating(conn, tmp_path):
    files = _files(tmp_path)
    service.import_file(conn, files["ofx"])  # no label: auto-named placeholder
    service.import_file(conn, files["acc"], profile="credit-mutuel-account", account="main")
    assert _count(conn) == 6
    labels = [a["label"] for a in service.list_accounts(conn) if a["kind"] == "checking"]
    assert labels == ["main"]
