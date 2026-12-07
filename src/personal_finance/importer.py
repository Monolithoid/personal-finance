"""Import raw accounts into the ledger without ever duplicating an operation.

Two exports of the same account (OFX and CSV, or overlapping periods) describe the
same operations with slightly different labels (OFX names are truncated, '&' becomes
'-'). An operation is the same when account, date and amount match and the labels are
compatible; each stored row matches at most one incoming row per import, so genuinely
identical operations on the same day stay separate.
"""

from __future__ import annotations

from dataclasses import replace
import re
import sqlite3
import unicodedata

from .models import CARD, CHECKING, ImportResult, RawAccount, RawTransaction

_NON_ALNUM = re.compile(r"[^A-Z0-9]")


def _norm(label: str) -> str:
    """Uppercase, accents and punctuation removed: 'Café & Co' == 'CAFE - CO'."""
    decomposed = unicodedata.normalize("NFKD", label.upper())
    return _NON_ALNUM.sub("", "".join(c for c in decomposed if not unicodedata.combining(c)))


def labels_compatible(a: str, b: str) -> bool:
    """Same label, or one is a truncated form of the other. Empty labels never match
    a non-empty one."""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return na == nb
    return na.startswith(nb) or nb.startswith(na)


def get_or_create_account(
    conn: sqlite3.Connection,
    kind: str,
    ref: str | None,
    label: str | None = None,
    parent_id: int | None = None,
) -> int:
    if kind == CARD and ref:
        ref = ref[-4:]  # canonical key: never store a full card number
    row = conn.execute(
        "SELECT id FROM accounts WHERE kind = ? AND ref IS ?", (kind, ref)
    ).fetchone()
    if row:
        if parent_id is not None:
            conn.execute(
                "UPDATE accounts SET parent_id = ? WHERE id = ? AND parent_id IS NULL",
                (parent_id, row["id"]),
            )
        return row["id"]
    if label is None:
        n = conn.execute("SELECT COUNT(*) FROM accounts WHERE kind = ?", (kind,)).fetchone()[0]
        label = f"{kind}-{n + 1}"  # never derived from the bank reference
    base, i = label, 1
    while conn.execute("SELECT 1 FROM accounts WHERE label = ?", (label,)).fetchone():
        i += 1
        label = f"{base}-{i}"
    cur = conn.execute(
        "INSERT INTO accounts (label, kind, ref, parent_id) VALUES (?, ?, ?, ?)",
        (label, kind, ref, parent_id),
    )
    return cur.lastrowid


def _match(
    conn: sqlite3.Connection, account_id: int, tx: RawTransaction, claimed: set[int]
) -> sqlite3.Row | None:
    if tx.fitid:
        row = conn.execute(
            "SELECT * FROM transactions WHERE account_id = ? AND fitid = ?",
            (account_id, tx.fitid),
        ).fetchone()
        if row and row["id"] not in claimed and row["date"] == tx.date and row["amount_cents"] == tx.amount_cents:
            return row
    candidates = [
        r
        for r in conn.execute(
            "SELECT * FROM transactions WHERE account_id = ? AND date = ? AND amount_cents = ?",
            (account_id, tx.date, tx.amount_cents),
        )
        if r["id"] not in claimed
        and not (tx.fitid and r["fitid"])  # both have ids and the ids differ: distinct operations
        and labels_compatible(r["label"], tx.label)
    ]
    if not candidates:
        return None
    # Prefer the exact label, then the closest length.
    candidates.sort(key=lambda r: (_norm(r["label"]) != _norm(tx.label), abs(len(r["label"]) - len(tx.label))))
    return candidates[0]


def import_account(
    conn: sqlite3.Connection,
    account_id: int,
    transactions: list[RawTransaction],
    settlement_prefixes: tuple[str, ...] = (),
) -> ImportResult:
    result = ImportResult()
    claimed: set[int] = set()
    prefixes = tuple(p.upper() for p in settlement_prefixes)
    for tx in transactions:
        internal = int(bool(prefixes) and tx.label.upper().startswith(prefixes))
        row = _match(conn, account_id, tx, claimed)
        if row is None and tx.fitid and conn.execute(
            "SELECT 1 FROM transactions WHERE account_id = ? AND fitid = ?", (account_id, tx.fitid)
        ).fetchone():
            result.warnings.append("an operation id is reused by a different operation; stored without id")
            tx = replace(tx, fitid=None)
        if row is None:
            cur = conn.execute(
                """INSERT INTO transactions
                   (account_id, date, value_date, label, amount_cents, fitid, category,
                    subcategory, category_source, balance_cents, is_internal)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    account_id, tx.date, tx.value_date, tx.label, tx.amount_cents, tx.fitid,
                    tx.category, tx.subcategory, "banque" if tx.category else None,
                    tx.balance_cents, internal,
                ),
            )
            claimed.add(cur.lastrowid)
            result.inserted += 1
        else:
            claimed.add(row["id"])
            _enrich(conn, row, tx, internal)
            result.merged += 1
        result.internal += internal
    return result


def _enrich(conn: sqlite3.Connection, row: sqlite3.Row, tx: RawTransaction, internal: int) -> None:
    """Complete a known operation with what the new export adds (never overwrite manual work)."""
    label = tx.label if len(tx.label) > len(row["label"]) else row["label"]
    fitid = row["fitid"] or tx.fitid
    value_date = row["value_date"] or tx.value_date
    balance = row["balance_cents"] if row["balance_cents"] is not None else tx.balance_cents
    category, subcategory, source = row["category"], row["subcategory"], row["category_source"]
    if source != "manuel" and tx.category and not category:
        category, subcategory, source = tx.category, tx.subcategory, "banque"
    conn.execute(
        """UPDATE transactions SET label = ?, fitid = ?, value_date = ?, balance_cents = ?,
           category = ?, subcategory = ?, category_source = ?, is_internal = MAX(is_internal, ?)
           WHERE id = ?""",
        (label, fitid, value_date, balance, category, subcategory, source, internal, row["id"]),
    )


def _resolve_checking(conn: sqlite3.Connection, raw: RawAccount, label: str | None, single: bool) -> int:
    """Find or create the ledger account for a non-card statement."""
    if label and single:
        row = conn.execute("SELECT * FROM accounts WHERE label = ?", (label,)).fetchone()
        if row is None:
            # An account auto-named by an earlier import (placeholder 'checking-1') is
            # renamed to the label rather than duplicated by a second account.
            known = None
            if raw.ref:
                known = conn.execute(
                    "SELECT id, label FROM accounts WHERE kind = ? AND ref = ?", (raw.kind, raw.ref)
                ).fetchone()
            else:
                same_kind = conn.execute("SELECT id, label FROM accounts WHERE kind = ?", (raw.kind,)).fetchall()
                known = same_kind[0] if len(same_kind) == 1 else None
            if known and re.fullmatch(rf"{raw.kind}-\d+", known["label"]):
                conn.execute("UPDATE accounts SET label = ? WHERE id = ?", (label, known["id"]))
                return known["id"]
            return get_or_create_account(conn, raw.kind, raw.ref, label=label)
        if raw.ref and row["ref"] and row["ref"] != raw.ref:
            raise ValueError("account mismatch: this file belongs to a different account than the label given")
        if raw.ref and not row["ref"]:
            conn.execute("UPDATE accounts SET ref = ? WHERE id = ?", (raw.ref, row["id"]))
        return row["id"]
    if raw.ref:
        found = conn.execute(
            "SELECT id FROM accounts WHERE kind = ? AND ref = ?", (raw.kind, raw.ref)
        ).fetchone()
        if found:
            return found["id"]
        # a CSV-first account has no reference yet: adopt it when it is the only candidate
        orphans = conn.execute(
            "SELECT id FROM accounts WHERE kind = ? AND ref IS NULL", (raw.kind,)
        ).fetchall()
        if len(orphans) == 1 and not label:
            conn.execute("UPDATE accounts SET ref = ? WHERE id = ?", (raw.ref, orphans[0]["id"]))
            return orphans[0]["id"]
    return get_or_create_account(conn, raw.kind, raw.ref, label=label if single else None)


def import_raw_accounts(
    conn: sqlite3.Connection,
    raw_accounts: list[RawAccount],
    *,
    account_label: str | None = None,
    settlement_prefixes: tuple[str, ...] = (),
) -> ImportResult:
    """Import parsed accounts into the ledger.

    `account_label` names the account the file belongs to (created if missing). It is
    required for CSV exports (no bank reference inside) and optional for OFX; it applies
    only when the file holds exactly one non-card statement, otherwise each statement is
    resolved by its own reference. Cards attach to the file's checking account and are
    keyed by the last four characters of their masked number.
    """
    non_cards = [r for r in raw_accounts if r.kind != CARD]
    single = len(non_cards) == 1
    if account_label and not single and non_cards:
        raise ValueError("an account name cannot be given to a file holding several accounts")
    ids: dict[int, int] = {}
    checking_id: int | None = None
    for i, raw in enumerate(raw_accounts):
        if raw.kind != CARD:
            ids[i] = _resolve_checking(conn, raw, account_label, single)
            if raw.kind == CHECKING and checking_id is None:
                checking_id = ids[i]
    if checking_id is None and account_label:  # card-only CSV: the label names the owner account
        row = conn.execute("SELECT id FROM accounts WHERE label = ?", (account_label,)).fetchone()
        checking_id = row["id"] if row else get_or_create_account(conn, CHECKING, None, label=account_label)
    if checking_id is None:
        rows = conn.execute("SELECT id FROM accounts WHERE kind = 'checking'").fetchall()
        checking_id = rows[0]["id"] if len(rows) == 1 else None
    total = ImportResult()
    for i, raw in enumerate(raw_accounts):
        acc_id = ids[i] if i in ids else get_or_create_account(conn, CARD, raw.ref, parent_id=checking_id)
        total.add(import_account(conn, acc_id, raw.transactions, settlement_prefixes))
        _describe(conn, acc_id, raw)
    return total


def _describe(conn: sqlite3.Connection, account_id: int, raw: RawAccount) -> None:
    """What an export says of the account itself. A bank name already there is kept."""
    bank = " ".join((raw.bank or "").split())[:40]
    if bank and bank.isprintable():
        conn.execute("UPDATE accounts SET bank = ? WHERE id = ? AND bank IS NULL", (bank, account_id))
    if raw.balance:
        conn.execute(
            "INSERT OR REPLACE INTO statement_balances (account_id, date, cents) VALUES (?, ?, ?)",
            (account_id, *raw.balance),
        )
