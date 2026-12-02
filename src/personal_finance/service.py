"""Business layer: plain functions, no web or CLI dependency.

Called by the CLI today, and by the web site, the assistant tools and an optional MCP
server later. Amounts are integer cents; debits are negative.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .importer import import_raw_accounts
from .models import ImportResult
from .readers.csv_profile import check_balance_chain, load_profile, read_csv
from .readers.ofx import read_ofx


def import_file(
    conn: sqlite3.Connection,
    path: Path | str,
    *,
    profile: str | None = None,
    account: str | None = None,
) -> ImportResult:
    """Import an OFX file (profile=None, detected by extension) or a CSV with a profile."""
    path = Path(path)
    if path.suffix.lower() == ".ofx":
        raw, prefixes, fmt = read_ofx(path), ("RELEVE CARTE",), "ofx"
    else:
        if not profile:
            raise ValueError("a CSV import needs a profile (see list_profiles)")
        if not account:
            raise ValueError("a CSV import needs an account label (CSV has no account reference)")
        prof = load_profile(profile)
        raw, prefixes, fmt = read_csv(path, prof), prof.settlement_label_prefixes, prof.name
    result = import_raw_accounts(conn, raw, account_label=account, settlement_prefixes=prefixes)
    if fmt != "ofx":
        for acc in raw:
            result.warnings.extend(check_balance_chain(acc.transactions))
    conn.execute(
        "INSERT INTO imports (format, inserted, merged) VALUES (?, ?, ?)",
        (fmt, result.inserted, result.merged),
    )
    conn.commit()
    return result


def list_accounts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT a.label, a.kind, p.label AS parent, COUNT(t.id) AS transactions,
                  MIN(t.date) AS first_date, MAX(t.date) AS last_date
           FROM accounts a LEFT JOIN accounts p ON p.id = a.parent_id
           LEFT JOIN transactions t ON t.account_id = a.id
           GROUP BY a.id ORDER BY a.id"""
    )
    return [dict(r) for r in rows]


def list_transactions(
    conn: sqlite3.Connection,
    *,
    account: str | None = None,
    since: str | None = None,
    until: str | None = None,
    category: str | None = None,
    limit: int = 100,
) -> list[dict]:
    sql = """SELECT t.id, t.date, t.label, t.amount_cents, t.category, t.subcategory,
                    t.category_source, t.is_internal, a.label AS account
             FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE 1 = 1"""
    args: list = []
    if account:
        sql += " AND (a.label = ? OR a.parent_id = (SELECT id FROM accounts WHERE label = ?))"
        args += [account, account]
    if since:
        sql += " AND t.date >= ?"
        args.append(since)
    if until:
        sql += " AND t.date <= ?"
        args.append(until)
    if category:
        sql += " AND t.category = ?"
        args.append(category)
    sql += " ORDER BY t.date DESC, t.id DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in conn.execute(sql, args)]


def aggregate(
    conn: sqlite3.Connection,
    *,
    by: str = "category",
    since: str | None = None,
    until: str | None = None,
    include_internal: bool = False,
) -> list[dict]:
    """Totals in cents grouped by 'category' or 'month'. Internal transfers (card
    settlement) are excluded by default so card purchases are not counted twice."""
    keys = {"category": "COALESCE(t.category, '(none)')", "month": "substr(t.date, 1, 7)"}
    if by not in keys:
        raise ValueError(f"cannot group by {by!r}")
    sql = f"""SELECT {keys[by]} AS key, SUM(t.amount_cents) AS total_cents, COUNT(*) AS n
              FROM transactions t WHERE 1 = 1"""
    args: list = []
    if not include_internal:
        sql += " AND t.is_internal = 0"
    if since:
        sql += " AND t.date >= ?"
        args.append(since)
    if until:
        sql += " AND t.date <= ?"
        args.append(until)
    sql += f" GROUP BY {keys[by]} ORDER BY total_cents"
    return [dict(r) for r in conn.execute(sql, args)]


def set_category(
    conn: sqlite3.Connection, transaction_id: int, category: str, subcategory: str | None = None
) -> None:
    """Manual categorisation: kept over any later import or automatic proposal."""
    cur = conn.execute(
        "UPDATE transactions SET category = ?, subcategory = ?, category_source = 'manuel' WHERE id = ?",
        (category, subcategory, transaction_id),
    )
    if cur.rowcount == 0:
        raise ValueError(f"unknown transaction: {transaction_id}")
    conn.commit()
