"""Business layer: plain functions, no web or CLI dependency.

Called by the CLI today, and by the web site, the assistant tools and an optional MCP
server later. Amounts are integer cents; debits are negative.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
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
    if not any(acc.transactions for acc in raw):
        # before any write: not an import, so the export reminder must not be reset
        raise ValueError("no operation found in this file")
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


def account_balances(conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """Last balance known from an export, per account label: (cents, date).

    Operations of one day have no reliable order, so the closing balance is the one no
    other operation of that day starts from. Accounts where that is ambiguous are left out.
    """
    rows = conn.execute(
        """SELECT a.label, t.date, t.amount_cents, t.balance_cents
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE t.balance_cents IS NOT NULL
             AND t.date = (SELECT MAX(date) FROM transactions
                           WHERE account_id = t.account_id AND balance_cents IS NOT NULL)"""
    )
    days: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for row in rows:
        days.setdefault((row["label"], row["date"]), []).append(row)
    result = {}
    for (label, day), ops in days.items():
        starts = [op["balance_cents"] - op["amount_cents"] for op in ops]
        closing = []
        for op in ops:
            if op["balance_cents"] in starts:
                starts.remove(op["balance_cents"])
            else:
                closing.append(op["balance_cents"])
        if len(closing) == 1:
            result[label] = (closing[0], day)
    return result


def _filters(
    account: str | None, since: str | None, until: str | None, category: str | None, text: str | None
) -> tuple[str, list]:
    sql, args = "", []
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
    if text:
        sql += " AND t.label LIKE ? ESCAPE '!'"
        escaped = text.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        args.append(f"%{escaped}%")
    return sql, args


def list_transactions(
    conn: sqlite3.Connection,
    *,
    account: str | None = None,
    since: str | None = None,
    until: str | None = None,
    category: str | None = None,
    text: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    """Newest first. `account` includes the cards attached to it."""
    where, args = _filters(account, since, until, category, text)
    sql = f"""SELECT t.id, t.date, t.label, t.amount_cents, t.category, t.subcategory,
                     t.category_source, t.is_internal, a.label AS account
              FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE 1 = 1{where}
              ORDER BY t.date DESC, t.id DESC LIMIT ? OFFSET ?"""
    return [dict(r) for r in conn.execute(sql, [*args, limit, offset])]


def count_transactions(
    conn: sqlite3.Connection,
    *,
    account: str | None = None,
    since: str | None = None,
    until: str | None = None,
    category: str | None = None,
    text: str | None = None,
) -> int:
    where, args = _filters(account, since, until, category, text)
    sql = f"SELECT COUNT(*) FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE 1 = 1{where}"
    return conn.execute(sql, args).fetchone()[0]


def list_categories(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT DISTINCT category FROM transactions WHERE category IS NOT NULL ORDER BY 1")
    return [r[0] for r in rows]


def last_import_date(conn: sqlite3.Connection) -> date | None:
    """Day (UTC) of the latest import."""
    value = conn.execute("SELECT MAX(imported_at) FROM imports").fetchone()[0]
    return datetime.fromisoformat(value).date() if value else None


def days_since_import(conn: sqlite3.Connection, today: date | None = None) -> int | None:
    last = last_import_date(conn)
    if last is None:
        return None
    return ((today or datetime.now(timezone.utc).date()) - last).days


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
