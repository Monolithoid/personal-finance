"""Business layer: plain functions, no web or CLI dependency.

Called by the CLI today, and by the web site, the assistant tools and an optional MCP
server later. Amounts are integer cents; debits are negative.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from . import layouts
from .importer import import_raw_accounts
from .models import ImportResult
from .readers.csv_profile import check_balance_chain, load_profile, read_csv, settlement_prefixes
from .readers.ofx import read_ofx


NO_CATEGORY = "(none)"  # stands for "not categorised" in filters and totals


MAX_PROFILE = 2000


MAX_ACCOUNT_NAME = 40


def get_profile(conn: sqlite3.Connection) -> str:
    """What the owner says about their life, to help file operations."""
    row = conn.execute("SELECT value FROM settings WHERE name = 'profile'").fetchone()
    return row[0] if row else ""


def set_profile(conn: sqlite3.Connection, text: str) -> None:
    text = "\n".join(text.splitlines()).strip()
    if len(text) > MAX_PROFILE or any(not (c.isprintable() or c in "\n\t") for c in text):
        raise ValueError(f"the profile must be at most {MAX_PROFILE} printable characters")
    conn.execute(
        "INSERT INTO settings (name, value) VALUES ('profile', ?) ON CONFLICT (name) DO UPDATE SET value = excluded.value",
        (text,),
    )
    conn.commit()


def tutorial_done(conn: sqlite3.Connection) -> bool:
    """Whether the person has read the tutorial at least once."""
    return conn.execute("SELECT 1 FROM settings WHERE name = 'tutorial_done'").fetchone() is not None


def finish_tutorial(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("INSERT OR IGNORE INTO settings (name, value) VALUES ('tutorial_done', '1')")


def import_file(
    conn: sqlite3.Connection,
    path: Path | str,
    *,
    profile: str | None = None,
    account: str | None = None,
    client=None,
) -> ImportResult:
    """Import an OFX file (detected by extension) or a CSV.

    The layout of a CSV is the profile given, else the one recognised from its columns,
    else the one `client` (the AI advisor) reads from its first lines."""
    path = Path(path)
    learned = None
    if path.suffix.lower() == ".ofx":
        raw, prefixes, fmt = read_ofx(path), settlement_prefixes(), "ofx"
    else:
        if not account:
            raise ValueError("a CSV import needs an account label (CSV has no account reference)")
        prof = load_profile(profile) if profile else layouts.known(conn, path)
        if prof is None:
            if client is None:
                raise ValueError("unknown CSV layout")
            prof = learned = layouts.learn(path, client)
        try:
            raw = read_csv(path, prof)
        except ValueError:
            if learned:
                raise ValueError(layouts.UNREADABLE) from None
            raise
        # a learned layout says nothing of card statements: what the known banks write applies
        prefixes = settlement_prefixes() if prof.name == layouts.LEARNED else prof.settlement_label_prefixes
        fmt = prof.name
        if learned and not _agrees_with_ledger(conn, account, raw):
            raise ValueError(layouts.UNREADABLE)
    if not any(acc.transactions for acc in raw):
        # before any write: not an import, so the export reminder must not be reset
        raise ValueError("no operation found in this file")
    result = import_raw_accounts(conn, raw, account_label=account, settlement_prefixes=prefixes)
    if fmt != "ofx":
        for acc in raw:
            result.warnings.extend(check_balance_chain(acc.transactions))
    if learned:
        layouts.remember(conn, path, learned)
        result.learned = dict(learned.columns)
    conn.execute(
        "INSERT INTO imports (format, inserted, merged) VALUES (?, ?, ?)",
        (fmt, result.inserted, result.merged),
    )
    conn.commit()
    return result


def _agrees_with_ledger(conn: sqlite3.Connection, account: str, raw: list) -> bool:
    """Whether a file read with a new layout shows the operations already known. A wrong
    date or sign would add every operation a second time."""
    for acc in raw:
        owner = "p.label = ? AND a.kind = 'card'" if acc.kind == "card" else "a.label = ?"
        known = {
            (r["date"], r["amount_cents"])
            for r in conn.execute(
                f"""SELECT t.date, t.amount_cents FROM transactions t JOIN accounts a ON a.id = t.account_id
                    LEFT JOIN accounts p ON p.id = a.parent_id WHERE {owner}""",
                (account,),
            )
        }
        if not known:
            continue
        first, last = min(known)[0], max(known)[0]
        shared = [t for t in acc.transactions if first <= t.date <= last]
        if len(shared) >= 3 and 2 * sum((t.date, t.amount_cents) in known for t in shared) < len(shared):
            return False
    return not raw or any(t.amount_cents for acc in raw for t in acc.transactions)


def list_accounts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT a.label, a.kind, a.bank, p.label AS parent, COUNT(t.id) AS transactions,
                  MIN(t.date) AS first_date, MAX(t.date) AS last_date
           FROM accounts a LEFT JOIN accounts p ON p.id = a.parent_id
           LEFT JOIN transactions t ON t.account_id = a.id
           GROUP BY a.id ORDER BY a.id"""
    )
    return [dict(r) for r in rows]


def _closing(ops: list[sqlite3.Row]) -> int | None:
    """Balance at the end of a day. Operations of one day have no reliable order, so it is
    the balance no other operation of that day starts from; None when that is ambiguous."""
    starts = [op["balance_cents"] - op["amount_cents"] for op in ops]
    closing = []
    for op in ops:
        if op["balance_cents"] in starts:
            starts.remove(op["balance_cents"])
        else:
            closing.append(op["balance_cents"])
    return closing[0] if len(closing) == 1 else None


def _balance_days(conn: sqlite3.Connection) -> dict[str, dict[str, list[sqlite3.Row]]]:
    """Operations carrying an exported balance, per account label then day, oldest first."""
    rows = conn.execute(
        """SELECT a.label, t.date, t.amount_cents, t.balance_cents
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE t.balance_cents IS NOT NULL ORDER BY a.id, t.date, t.id"""
    )
    result: dict[str, dict[str, list[sqlite3.Row]]] = {}
    for row in rows:
        result.setdefault(row["label"], {}).setdefault(row["date"], []).append(row)
    return result


def _day_balances(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Balance known at the end of some days, per account label. The balances written next
    to operations come first; the one a statement gives fills the other days."""
    result: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        """SELECT a.label, s.date, s.cents FROM statement_balances s
           JOIN accounts a ON a.id = s.account_id ORDER BY a.id, s.date"""
    ):
        result.setdefault(row["label"], {})[row["date"]] = row["cents"]
    for label, days in _balance_days(conn).items():
        for day, ops in days.items():
            cents = _closing(ops)
            if cents is not None:
                result.setdefault(label, {})[day] = cents
    return result


def account_balances(conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """Last balance known from an export, per account label: (cents, date). Accounts whose
    last day is ambiguous are left out."""
    unsure = {label: max(days) for label, days in _balance_days(conn).items()}
    result = {}
    for label, days in _day_balances(conn).items():
        day = max(days)
        if unsure.get(label, "") <= day:
            result[label] = (days[day], day)
    return result


def balance_history(conn: sqlite3.Connection) -> dict[str, list[tuple[str, int]]]:
    """Balance at the end of each month, per account label: (month, cents), oldest first,
    from exported balances only. A month without any keeps the previous figure."""
    result = {}
    for label, days in _day_balances(conn).items():
        known = {day[:7]: days[day] for day in sorted(days)}
        points, cents = [], 0
        for key in _month_range(min(known), max(known)):
            cents = known.get(key, cents)
            points.append((key, cents))
        result[label] = points
    return result


def _month_range(first: str, last: str) -> list[str]:
    """Every 'yyyy-mm' from `first` to `last`, both included."""
    start, end = (int(m[:4]) * 12 + int(m[5:7]) - 1 for m in (first, last))
    return [f"{n // 12:04d}-{n % 12 + 1:02d}" for n in range(start, end + 1)]


def ofx_accounts(conn: sqlite3.Connection) -> list[str]:
    """Accounts created or completed by an OFX file (only OFX gives their reference): the
    ones a CSV file may then add to."""
    rows = conn.execute("SELECT label FROM accounts WHERE kind != 'card' AND ref IS NOT NULL ORDER BY id")
    return [r["label"] for r in rows]


def set_bank(conn: sqlite3.Connection, account: str, bank: str) -> None:
    """The name of the bank of an account and of its cards; empty forgets it."""
    bank = " ".join(bank.split())
    if len(bank) > MAX_ACCOUNT_NAME or not bank.isprintable():
        raise ValueError("invalid bank name")
    row = conn.execute("SELECT id FROM accounts WHERE label = ?", (account,)).fetchone()
    if row is None:
        raise ValueError("unknown account")
    conn.execute("UPDATE accounts SET bank = ? WHERE id = ? OR parent_id = ?", (bank or None, row["id"], row["id"]))
    conn.commit()


def rename_account(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Give an account another name. ValueError if unknown, or the name unusable or taken."""
    new = new.strip()
    if not new or len(new) > MAX_ACCOUNT_NAME or not new.isprintable():
        raise ValueError("invalid account name")
    if not conn.execute("SELECT 1 FROM accounts WHERE label = ?", (old,)).fetchone():
        raise ValueError("unknown account")
    if new != old and conn.execute("SELECT 1 FROM accounts WHERE label = ?", (new,)).fetchone():
        raise ValueError("account name already used")
    conn.execute("UPDATE accounts SET label = ? WHERE label = ?", (new, old))
    conn.commit()


def _removed(conn: sqlite3.Connection, account: str) -> list[sqlite3.Row]:
    """The account and the cards debited from it, cards first. ValueError if unknown."""
    row = conn.execute("SELECT id FROM accounts WHERE label = ?", (account,)).fetchone()
    if row is None:
        raise ValueError("unknown account")
    return conn.execute(
        """SELECT id, label, kind, parent_id FROM accounts WHERE id = ? OR parent_id = ?
           ORDER BY id = ?, id""",
        (row["id"], row["id"], row["id"]),
    ).fetchall()


def deletion(conn: sqlite3.Connection, account: str) -> dict:
    """What deleting an account would take with it: the accounts, their operations, and
    those the owner has confirmed for child support or the tax return."""
    gone = _removed(conn, account)
    mine = f"SELECT id FROM transactions WHERE account_id IN ({','.join('?' * len(gone))})"
    ids = [a["id"] for a in gone]
    marked = " UNION ".join(
        f"SELECT transaction_id FROM {table} WHERE status = 'confirmed' AND transaction_id IN ({mine})"
        for table in ("support", "received_support", "tax_leads")
    )
    return {
        "accounts": [a["label"] for a in gone],
        "operations": conn.execute(f"SELECT COUNT(*) FROM ({mine})", ids).fetchone()[0],
        "for_taxes": conn.execute(f"SELECT COUNT(*) FROM ({marked})", ids * 3).fetchone()[0],
    }


def delete_account(conn: sqlite3.Connection, account: str) -> int:
    """Erase an account, the cards debited from it and their operations. Returns the number
    of operations erased. ValueError if unknown.

    When the last card of an account goes, the card statement lines of that account count as
    spending again: nothing else tells what they paid.
    """
    gone = _removed(conn, account)
    erased = 0
    with conn:
        for a in gone:
            ids = [r["id"] for r in conn.execute("SELECT id FROM transactions WHERE account_id = ?", (a["id"],))]
            # a later import may give these numbers to other operations: forget what was decided
            conn.executemany(
                "DELETE FROM checks WHERE substr(key, instr(key, ':') + 1) = ? AND key NOT LIKE 'missing:%'",
                [(str(i),) for i in ids],
            )
            conn.execute("DELETE FROM transactions WHERE account_id = ?", (a["id"],))
            conn.execute("DELETE FROM accounts WHERE id = ?", (a["id"],))
            erased += len(ids)
        target = gone[-1]
        if target["kind"] == "card":
            parent = target["parent_id"]
            if not conn.execute("SELECT 1 FROM accounts WHERE kind = 'card' AND parent_id IS ?", (parent,)).fetchone():
                conn.execute(
                    """UPDATE transactions SET is_internal = 0
                       WHERE is_internal = 1 AND (account_id = ? OR ? IS NULL)""",
                    (parent, parent),
                )
    return erased


def _filters(
    account: str | None, since: str | None, until: str | None, category: str | None, text: str | None,
    waiting: bool = False, only: list[int] | None = None,
) -> tuple[str, list]:
    sql, args = "", []
    if only is not None:  # one bound value whatever the number of ids
        sql += " AND t.id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(only))
    if waiting:  # a proposal is waiting for the owner's decision
        sql += " AND t.is_internal = 0 AND t.id IN (SELECT transaction_id FROM proposals WHERE rejected = 0)"
    if account:
        sql += " AND (a.label = ? OR a.parent_id = (SELECT id FROM accounts WHERE label = ?))"
        args += [account, account]
    if since:
        sql += " AND t.date >= ?"
        args.append(since)
    if until:
        sql += " AND t.date <= ?"
        args.append(until)
    if category == NO_CATEGORY:
        sql += " AND t.category IS NULL"
    elif category:
        sql += " AND t.category = ?"
        args.append(category)
    if text:  # spaces count: padded, so that "PA " also finds a label ending in PA
        sql += " AND ' ' || t.label || ' ' LIKE ? ESCAPE '!'"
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
    waiting: bool = False,
    only: list[int] | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    """Newest first. `account` includes the cards attached to it."""
    where, args = _filters(account, since, until, category, text, waiting, only)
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
    waiting: bool = False,
    only: list[int] | None = None,
) -> int:
    where, args = _filters(account, since, until, category, text, waiting, only)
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
    keys = {"category": f"COALESCE(t.category, '{NO_CATEGORY}')", "month": "substr(t.date, 1, 7)"}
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


def category_ranking(conn: sqlite3.Connection) -> tuple[list[str], set[str]]:
    """Over the whole ledger, internal transfers excluded: the categories that cost money,
    biggest first, and those that bring money in. Independent of any filter, so that a
    category keeps its place (and its colour on the site) from one view to another."""
    rows = [r for r in aggregate(conn, by="category") if r["key"] != "(none)"]  # smallest total first
    return [r["key"] for r in rows if r["total_cents"] < 0], {r["key"] for r in rows if r["total_cents"] > 0}


def monthly_spending(conn: sqlite3.Connection, months: int | None = 12) -> list[tuple[str, dict[str | None, int]]]:
    """Debits per calendar month and category, as positive cents, internal transfers
    excluded. The `months` months (None: all) ending with the latest one that has a debit,
    oldest first, empty months included; nothing when there is no debit."""
    first, last = conn.execute(
        """SELECT MIN(substr(date, 1, 7)), MAX(substr(date, 1, 7))
           FROM transactions WHERE amount_cents < 0 AND is_internal = 0"""
    ).fetchone()
    if last is None:
        return []
    keys = _month_range(first, last) if months is None else _month_range(_months_before(last, months - 1), last)
    result: dict[str, dict[str | None, int]] = {key: {} for key in keys}
    rows = conn.execute(
        """SELECT substr(date, 1, 7) AS month, category, -SUM(amount_cents) AS cents
           FROM transactions WHERE amount_cents < 0 AND is_internal = 0 AND substr(date, 1, 7) >= ?
           GROUP BY month, category""",
        (keys[0],),
    )
    for r in rows:
        if r["month"] in result:
            result[r["month"]][r["category"]] = r["cents"]
    return list(result.items())


def _months_before(month: str, count: int) -> str:
    n = int(month[:4]) * 12 + int(month[5:7]) - 1 - count
    return f"{n // 12:04d}-{n % 12 + 1:02d}"


def monthly_income(conn: sqlite3.Connection) -> dict[str, int]:
    """Money coming in per calendar month, internal transfers excluded."""
    rows = conn.execute(
        """SELECT substr(date, 1, 7) AS month, SUM(amount_cents) AS cents
           FROM transactions WHERE amount_cents > 0 AND is_internal = 0 GROUP BY month"""
    )
    return {r["month"]: r["cents"] for r in rows}


def latest_month_totals(conn: sqlite3.Connection) -> dict[str, tuple[str, int]]:
    """Per account label: its latest month with operations and the sum of that month."""
    rows = conn.execute(
        """SELECT a.label, substr(t.date, 1, 7) AS month, SUM(t.amount_cents) AS cents
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE t.is_internal = 0 GROUP BY a.id, month ORDER BY month"""
    )
    return {r["label"]: (r["month"], r["cents"]) for r in rows}


def get_transaction(conn: sqlite3.Connection, transaction_id: int) -> dict | None:
    """One operation, with the number of others carrying exactly the same label that a
    manual choice could be extended to (those not already categorised by hand; accepting a
    proposal is not typing it)."""
    row = conn.execute(
        """SELECT t.id, t.date, t.label, t.amount_cents, t.category, t.subcategory,
                  t.category_source, t.is_internal, a.label AS account,
                  (SELECT COUNT(*) FROM transactions o WHERE o.label = t.label AND o.id != t.id
                   AND (o.category_source IS NOT 'manuel' OR o.accepted_from IS NOT NULL)) AS same_label
           FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?""",
        (transaction_id,),
    ).fetchone()
    return dict(row) if row else None


def list_category_pairs(conn: sqlite3.Connection) -> list[tuple[str, str | None]]:
    """Every (category, subcategory) in use, the category alone included."""
    rows = conn.execute("SELECT DISTINCT category, subcategory FROM transactions WHERE category IS NOT NULL")
    pairs = {(r[0], r[1]) for r in rows}
    pairs |= {(category, None) for category, _ in pairs}
    return sorted(pairs, key=lambda p: (p[0].lower(), (p[1] or "").lower()))


def list_subcategories(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT DISTINCT subcategory FROM transactions WHERE subcategory IS NOT NULL ORDER BY 1")
    return [r[0] for r in rows]


def set_category(
    conn: sqlite3.Connection,
    transaction_id: int,
    category: str,
    subcategory: str | None = None,
    *,
    same_label: bool = False,
) -> int:
    """Manual categorisation: kept over any later import or automatic proposal.

    `same_label` extends it to the operations with exactly the same label, except those
    already categorised by hand (accepted proposals are replaced). Returns the number of operations changed."""
    cur = conn.execute(
        """UPDATE transactions SET category = ?, subcategory = ?, category_source = 'manuel', accepted_from = NULL
           WHERE id = ?""",
        (category, subcategory, transaction_id),
    )
    if cur.rowcount == 0:
        raise ValueError(f"unknown transaction: {transaction_id}")
    changed = 1
    if same_label:
        changed += conn.execute(
            """UPDATE transactions SET category = ?, subcategory = ?, category_source = 'manuel', accepted_from = NULL
               WHERE label = (SELECT label FROM transactions WHERE id = ?) AND id != ?
               AND (category_source IS NOT 'manuel' OR accepted_from IS NOT NULL)""",
            (category, subcategory, transaction_id, transaction_id),
        ).rowcount
    # a choice made by hand closes what was proposed for these operations
    conn.execute(
        """DELETE FROM proposals WHERE transaction_id IN (SELECT id FROM transactions
           WHERE id = ? OR (? AND category_source = 'manuel'
                            AND label = (SELECT label FROM transactions WHERE id = ?)
                            AND category = ? AND subcategory IS ?))""",
        (transaction_id, same_label, transaction_id, category, subcategory),
    )
    conn.commit()
    return changed
