"""Simple budget figures computed from the ledger: what comes back regularly, what the
deferred-debit card still owes, what the next weeks look like and how past months went.

Plain functions, integer cents, nothing sent anywhere. These are estimates: they only know
what was imported.
"""

from __future__ import annotations

import calendar
import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median

from . import service
from .categorize import key as label_key

# months between two occurrences: (shortest and longest gap in days, occurrences needed)
CADENCES = {1: (25, 36, 3), 3: (80, 100, 3), 12: (350, 380, 2)}
REGULAR = 0.7  # share of the gaps, and of the amounts, that must look alike
SPREAD = 0.3  # how far from the usual amount still looks alike
LATE_DAYS = 12  # beyond the longest gap, a recurring operation is considered over
HORIZON_DAYS = 30
_MONTH_WORDS = frozenset(
    "JANVIER FEVRIER FÉVRIER MARS AVRIL MAI JUIN JUILLET AOUT AOÛT SEPTEMBRE OCTOBRE NOVEMBRE DECEMBRE DÉCEMBRE".split()
)


@dataclass(frozen=True)
class Recurring:
    label: str  # of the latest occurrence
    account: str
    on_card: bool
    months: int  # 1, 3 or 12
    amount_cents: int  # usual amount, debit < 0
    last: date
    next: date  # expected
    count: int
    category: str | None
    key: str = ""  # names it in a form
    survival: bool = False  # "administrative survival", chosen by the owner
    marked: bool = False  # something was already said or proposed about it
    proposed_survival: bool = False  # of the LLM, waiting

    @property
    def monthly_cents(self) -> int:
        return round(self.amount_cents / self.months)


@dataclass(frozen=True)
class CardDue:
    cents: int  # positive: still to be debited
    since: date | None  # first purchase counted
    until: date  # latest card operation known
    exact: bool  # the last statement was found to the cent in the card operations
    statement: bool = True  # False: no card debit was ever seen, so nothing is counted


@dataclass(frozen=True)
class Upcoming:
    on: date
    item: Recurring


@dataclass(frozen=True)
class Projection:
    as_of: date
    balance_cents: int
    card_cents: int
    upcoming: list[Upcoming]

    @property
    def income_cents(self) -> int:
        return sum(u.item.amount_cents for u in self.upcoming if u.item.amount_cents > 0)

    @property
    def debit_cents(self) -> int:
        return -sum(u.item.amount_cents for u in self.upcoming if u.item.amount_cents < 0)

    @property
    def result_cents(self) -> int:
        return self.balance_cents - self.card_cents + self.income_cents - self.debit_cents


def add_months(day: date, months: int) -> date:
    n = day.year * 12 + day.month - 1 + months
    year, month = n // 12, n % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def alike(label: str, amount_cents: int) -> tuple[str, bool]:
    words, credit = label_key({"label": label, "amount_cents": amount_cents})
    return " ".join(w for w in words.split() if w not in _MONTH_WORDS), credit


@dataclass(frozen=True)
class Subscription:
    label: str  # of the latest payment
    account: str
    category: str  # as filed, with its subcategory
    last: date
    last_cents: int  # debit < 0
    count: int  # payments over the year
    total_cents: int  # debit < 0, over the year


def subscriptions(conn: sqlite3.Connection) -> list[Subscription]:
    """What was paid over the latest twelve months under a category or subcategory naming a
    subscription ("abonnement"), per alike label, the most expensive first."""
    latest = conn.execute("SELECT MAX(date) FROM transactions").fetchone()[0]
    if latest is None:
        return []
    rows = conn.execute(
        """SELECT t.date, t.label, t.amount_cents, t.category, t.subcategory, t.account_id, a.label AS account
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE t.is_internal = 0 AND t.amount_cents < 0 AND t.date > ? ORDER BY t.date, t.id""",
        (add_months(date.fromisoformat(latest), -12).isoformat(),),
    )
    groups: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for r in rows:
        if "abonnement" in f'{r["category"]} {r["subcategory"]}'.casefold():
            words = alike(r["label"], r["amount_cents"])[0] or r["label"]
            groups.setdefault((r["account_id"], words), []).append(r)
    found = []
    for ops in groups.values():
        o = ops[-1]
        filed = " · ".join(filter(None, (o["category"], o["subcategory"])))
        found.append(Subscription(o["label"], o["account"], filed, date.fromisoformat(o["date"]), o["amount_cents"],
                                  len(ops), sum(x["amount_cents"] for x in ops)))
    return sorted(found, key=lambda s: (s.total_cents, s.label))


def mark_key(account_id: int, words: str) -> str:
    return hashlib.sha256(f"{account_id}\0{words}".encode()).hexdigest()[:16]


def _marks(conn: sqlite3.Connection) -> dict[tuple[int, str], sqlite3.Row]:
    return {(r["account_id"], r["words"]): r for r in conn.execute("SELECT * FROM recurring_marks")}


def survival_spending(conn: sqlite3.Connection) -> dict[str, dict[str | None, int]]:
    """Per month ('YYYY-MM') then category, what was paid for the debits marked as
    administrative survival (positive cents)."""
    kept = {key for key, mark in _marks(conn).items() if mark["survival"]}
    if not kept:
        return {}
    rows = conn.execute(
        """SELECT substr(date, 1, 7) AS month, account_id, label, amount_cents, category FROM transactions
           WHERE is_internal = 0 AND amount_cents < 0"""
    )
    months: dict[str, dict[str | None, int]] = {}
    for r in rows:
        if (r["account_id"], alike(r["label"], r["amount_cents"])[0]) in kept:
            totals = months.setdefault(r["month"], {})
            totals[r["category"]] = totals.get(r["category"], 0) - r["amount_cents"]
    return months


def survival_expected(items: list[Recurring], months: list[str]) -> dict[str, dict[str | None, int]]:
    """Per month then category, the usual amount (positive cents) of the survival debits
    expected in that month and not seen yet: only months after their latest payment."""
    expected: dict[str, dict[str | None, int]] = {}
    for item in items:
        if not item.survival or item.amount_cents >= 0:
            continue
        for month in months:
            ahead = (int(month[:4]) - item.last.year) * 12 + int(month[5:7]) - item.last.month
            if ahead > 0 and ahead % item.months == 0:
                totals = expected.setdefault(month, {})
                totals[item.category] = totals.get(item.category, 0) - item.amount_cents
    return expected


def recurring(conn: sqlite3.Connection) -> list[Recurring]:
    """Operations still coming back every month, quarter or year, biggest first. "Still"
    is judged against the latest operation of the account, not against today."""
    rows = conn.execute(
        """SELECT t.date, t.label, t.amount_cents, t.category, t.account_id, a.label AS account, a.kind
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE t.is_internal = 0 ORDER BY t.date, t.id"""
    ).fetchall()
    latest: dict[int, date] = {}
    groups: dict[tuple, list[sqlite3.Row]] = {}
    for r in rows:
        latest[r["account_id"]] = date.fromisoformat(r["date"])
        words, credit = alike(r["label"], r["amount_cents"])
        if words:
            groups.setdefault((r["account_id"], words, credit), []).append(r)
    marks = _marks(conn)
    found = []
    for (account_id, words, credit), ops in groups.items():
        days = [date.fromisoformat(o["date"]) for o in ops]
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        if not gaps:
            continue
        for months, (low, high, needed) in CADENCES.items():
            if len(ops) < needed or not low <= median(gaps) <= high:
                continue
            if sum(low <= g <= high for g in gaps) < REGULAR * len(gaps):
                break
            recent = [o["amount_cents"] for o in ops[-6:]]
            usual = int(median(recent[-3:]))
            if sum(abs(a - usual) <= SPREAD * abs(usual) for a in recent) < REGULAR * len(recent):
                break
            last = days[-1]
            if (latest[account_id] - last).days > high + LATE_DAYS:
                break
            o = ops[-1]
            mark = None if credit else marks.get((account_id, words))
            said = {} if mark is None else {
                "marked": True, "survival": bool(mark["survival"]),
                "proposed_survival": bool(mark["proposed_survival"]),
            }
            found.append(Recurring(o["label"], o["account"], o["kind"] == "card", months, usual, last,
                                   add_months(last, months), len(ops), o["category"],
                                   mark_key(account_id, words), **said))
            break
    return sorted(found, key=lambda r: (-abs(r.monthly_cents), r.label))


def card_due(conn: sqlite3.Connection) -> CardDue | None:
    """Card purchases not yet debited from the current account.

    The latest card statement line is looked for in the card operations: the run of
    purchases whose sum is exactly its amount ends where the pending ones start. Without
    an exact run, everything after the statement date is counted, and said to be a guess.
    Without any statement line (immediate debit, unknown bank), nothing is counted.
    """
    ops = conn.execute(
        """SELECT t.date, t.amount_cents FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE a.kind = 'card' AND t.is_internal = 0 ORDER BY t.date, t.id"""
    ).fetchall()
    if not ops:
        return None
    statement = conn.execute(
        """SELECT t.date, t.amount_cents FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE a.kind != 'card' AND t.is_internal = 1 ORDER BY t.date DESC, t.id DESC LIMIT 1"""
    ).fetchone()
    until = date.fromisoformat(ops[-1]["date"])
    if statement is None:  # immediate debit, or a bank whose statement line is unknown
        return CardDue(0, None, until, False, statement=False)
    start, exact = 0, False
    sums = [0]
    for o in ops:
        sums.append(sums[-1] + o["amount_cents"])
    end_max = sum(o["date"] <= statement["date"] for o in ops)
    # latest end first; a run covers at most the two months before the statement
    floor = (date.fromisoformat(statement["date"]) - timedelta(days=62)).isoformat()
    for end in range(end_max, 0, -1):
        if ops[end - 1]["date"] < floor:
            break
        if any(
            sums[end] - sums[begin] == statement["amount_cents"]
            for begin in range(end - 1, -1, -1)
            if ops[begin]["date"] >= floor
        ):
            start, exact = end, True
            break
    if not exact:
        start = end_max
    pending = ops[start:]
    return CardDue(
        -sum(o["amount_cents"] for o in pending),
        date.fromisoformat(pending[0]["date"]) if pending else None,
        until,
        exact,
    )


def projection(conn: sqlite3.Connection, items: list[Recurring] | None = None) -> Projection | None:
    """The current accounts a month after their last known balance, counting only what is
    already owed on the card and what comes back regularly. None without any balance."""
    balances = service.account_balances(conn)
    checking = {a["label"] for a in service.list_accounts(conn) if a["kind"] == "checking"}
    known = [balances[label] for label in checking if label in balances]
    if not known:
        return None
    as_of = date.fromisoformat(min(on for _, on in known))
    end = as_of + timedelta(days=HORIZON_DAYS)
    upcoming = []
    for item in recurring(conn) if items is None else items:
        if item.on_card or item.account not in checking:
            continue
        step, on = 1, item.next
        while on <= end:
            upcoming.append(Upcoming(max(on, as_of + timedelta(days=1)), item))
            step += 1
            on = add_months(item.last, item.months * step)
    due = card_due(conn)
    return Projection(as_of, sum(c for c, _ in known), due.cents if due else 0,
                      sorted(upcoming, key=lambda u: (u.on, u.item.label)))


@dataclass(frozen=True)
class Charge:
    category: str | None
    fixed_cents: int  # per month, from the recurring debits (positive)
    everyday_cents: int  # the other debits of a usual month (positive)
    survival_cents: int = 0  # the part of fixed_cents marked as administrative survival

    @property
    def total_cents(self) -> int:
        return self.fixed_cents + self.everyday_cents


def usual_charges(
    conn: sqlite3.Connection, items: list[Recurring] | None = None, count: int = 12
) -> tuple[list[str], list[Charge]]:
    """What a usual month costs, per category, biggest first: the monthly share of the
    recurring debits, plus the median over the latest complete months of everything else.
    A category bought less than one month in two has no usual everyday amount. Returns the
    months used (none: nothing to say about everyday spending)."""
    items = recurring(conn) if items is None else items
    months = [m["month"] for m in months_overview(conn, count)]
    regular = {(r.account, alike(r.label, r.amount_cents)[0]) for r in items if r.amount_cents < 0}
    fixed: dict[str | None, int] = {}
    survival: dict[str | None, int] = {}
    for r in items:
        if r.amount_cents < 0:
            fixed[r.category] = fixed.get(r.category, 0) - r.monthly_cents
            if r.survival:
                survival[r.category] = survival.get(r.category, 0) - r.monthly_cents
    spent: dict[str | None, dict[str, int]] = {}
    rows = conn.execute(
        """SELECT substr(t.date, 1, 7) AS month, t.label, t.amount_cents, t.category, a.label AS account
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE t.is_internal = 0 AND t.amount_cents < 0"""
    )
    for r in rows:
        if r["month"] in months and (r["account"], alike(r["label"], r["amount_cents"])[0]) not in regular:
            per_month = spent.setdefault(r["category"], {})
            per_month[r["month"]] = per_month.get(r["month"], 0) - r["amount_cents"]
    charges = [
        Charge(c, fixed.get(c, 0), int(median(spent.get(c, {}).get(m, 0) for m in months)) if months else 0,
               survival.get(c, 0))
        for c in fixed.keys() | spent.keys()
    ]
    return months, sorted((c for c in charges if c.total_cents), key=lambda c: (-c.total_cents, c.category or ""))


def balance_path(p: Projection, everyday_cents: int = 0) -> list[int]:
    """The estimated balance of each day, from the last known one to the horizon: what is
    owed on the card is taken off at once, recurring operations on their day, and
    `everyday_cents` (a month of other spending) evenly."""
    path = []
    for n in range(HORIZON_DAYS + 1):
        on = p.as_of + timedelta(days=n)
        due = sum(u.item.amount_cents for u in p.upcoming if u.on <= on)
        path.append(p.balance_cents - p.card_cents + due - round(everyday_cents * n / HORIZON_DAYS))
    return path


def months_overview(conn: sqlite3.Connection, count: int = 12) -> list[dict]:
    """The latest complete months, oldest first: money in, money out (positive) and what
    was left. Internal transfers excluded. The latest month imported is never complete,
    and the first one only when it starts in its first days."""
    first, last = conn.execute("SELECT MIN(date), MAX(date) FROM transactions").fetchone()
    if first is None:
        return []
    rows = conn.execute(
        """SELECT substr(date, 1, 7) AS month,
                  SUM(MAX(amount_cents, 0)) AS income, -SUM(MIN(amount_cents, 0)) AS spending
           FROM transactions WHERE is_internal = 0 GROUP BY month ORDER BY month"""
    )
    full = [
        {"month": r["month"], "income": r["income"], "spending": r["spending"], "left": r["income"] - r["spending"]}
        for r in rows
        if r["month"] < last[:7] and (r["month"] > first[:7] or int(first[8:]) <= 5)
    ]
    return full[-count:]
