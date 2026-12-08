"""SQLite storage. The database lives in the data folder, never in the repository."""

from __future__ import annotations

import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

ENV_DATA_DIR = "PERSONAL_FINANCE_DATA"

OWNER_SCOPE = "."  # the owner's data sits at the root of the data folder
GUESTS = "users"   # each guest has a folder of their own below it
NOBODY = ""        # a web request without a signed-in person: no data at all
# Whose data is being served. None outside the web site (command line): the root folder.
_scope: ContextVar[str | None] = ContextVar("data_scope", default=None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id        INTEGER PRIMARY KEY,
    label     TEXT NOT NULL UNIQUE,
    kind      TEXT NOT NULL CHECK (kind IN ('checking', 'card', 'savings', 'other')),
    ref       TEXT,                     -- bank reference: private, never logged
    parent_id INTEGER REFERENCES accounts(id),
    currency  TEXT NOT NULL DEFAULT 'EUR',
    bank      TEXT,                     -- read in an export or typed by the owner
    UNIQUE (kind, ref)
);
CREATE TABLE IF NOT EXISTS transactions (
    id              INTEGER PRIMARY KEY,
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    date            TEXT NOT NULL,        -- ISO yyyy-mm-dd
    value_date      TEXT,
    label           TEXT NOT NULL,
    amount_cents    INTEGER NOT NULL,     -- debit < 0, exact integer
    fitid           TEXT,                 -- bank operation id (OFX)
    category        TEXT,
    subcategory     TEXT,
    category_source TEXT CHECK (category_source IN ('banque', 'regle', 'llm', 'manuel')),
    accepted_from   TEXT,                 -- 'regle' | 'llm': a choice of the owner made by accepting a proposal
    balance_cents   INTEGER,
    is_internal     INTEGER NOT NULL DEFAULT 0  -- card settlement etc.: not spending
);
CREATE INDEX IF NOT EXISTS tx_lookup ON transactions (account_id, date, amount_cents);
CREATE INDEX IF NOT EXISTS tx_category ON transactions (category);
CREATE UNIQUE INDEX IF NOT EXISTS tx_fitid ON transactions (account_id, fitid) WHERE fitid IS NOT NULL;
CREATE TABLE IF NOT EXISTS statement_balances (  -- balance an export gives for a whole account
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date       TEXT NOT NULL,
    cents      INTEGER NOT NULL,
    PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS imports (
    id          INTEGER PRIMARY KEY,
    format      TEXT NOT NULL,            -- ofx | csv profile name (no file name: may hold an account number)
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    inserted    INTEGER NOT NULL,
    merged      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS csv_layouts (    -- CSV layouts learned from the LLM
    header TEXT PRIMARY KEY,              -- column names, as JSON
    layout TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (       -- private notes of the owner
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recurring_marks (  -- what the owner says of a recurring debit
    account_id        INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    words             TEXT NOT NULL,        -- what makes its operations alike (budget.alike)
    kind              TEXT,                 -- a key of fixed.KINDS
    survival          INTEGER NOT NULL DEFAULT 0,  -- "administrative survival": cannot be cut
    proposed_kind     TEXT,                 -- of the LLM, waiting
    proposed_survival INTEGER,
    PRIMARY KEY (account_id, words)
);
CREATE TABLE IF NOT EXISTS checks (         -- movements flagged by checks.py
    key     TEXT PRIMARY KEY,
    verdict TEXT CHECK (verdict IN ('normal', 'verify')),    -- the owner's decision
    advice  TEXT CHECK (advice IN ('normal', 'verify')),     -- the opinion of the LLM
    note    TEXT
);
CREATE TABLE IF NOT EXISTS targets (        -- monthly spending targets per category
    category       TEXT PRIMARY KEY,
    target_cents   INTEGER,           -- the owner's
    proposed_cents INTEGER,           -- proposed by the LLM, waiting
    reason         TEXT
);
CREATE TABLE IF NOT EXISTS proposals (      -- categories waiting for the owner's decision
    transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
    category       TEXT NOT NULL,
    subcategory    TEXT,
    source         TEXT NOT NULL CHECK (source IN ('regle', 'llm')),
    confidence     REAL NOT NULL,
    rejected       INTEGER NOT NULL DEFAULT 0,
    turn           INTEGER NOT NULL DEFAULT 0   -- order of the answers, to review the oldest first
);
CREATE TABLE IF NOT EXISTS children (       -- those the owner pays support for
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    birth_date TEXT                       -- 'YYYY-MM-DD', optional
);
CREATE TABLE IF NOT EXISTS support (        -- an operation tied to a child (shared: one row per child)
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    child_id       INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    cents          INTEGER NOT NULL,        -- the child's share of the debit, positive
    status         TEXT NOT NULL CHECK (status IN ('confirmed', 'proposed', 'rejected')),
    reason         TEXT,                    -- of the LLM
    PRIMARY KEY (transaction_id, child_id)
);
CREATE TABLE IF NOT EXISTS received_support (  -- a credit that is, or may be, child support the owner received
    transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
    status         TEXT NOT NULL CHECK (status IN ('confirmed', 'proposed', 'rejected')),
    reason         TEXT                     -- of the LLM
);
CREATE TABLE IF NOT EXISTS child_boxes (    -- tax return box the LLM saw for a child and a year
    child_id INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    year     INTEGER NOT NULL,
    box      TEXT NOT NULL,
    reason   TEXT,
    PRIMARY KEY (child_id, year)
);
CREATE TABLE IF NOT EXISTS tax_leads (      -- an operation that may go on the tax return, besides support
    transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('confirmed', 'proposed', 'rejected'))
);
CREATE TABLE IF NOT EXISTS tax_notes (      -- what the LLM said of a kind for a year
    year   INTEGER NOT NULL,
    kind   TEXT NOT NULL,
    reason TEXT,
    PRIMARY KEY (year, kind)
);
"""


@contextmanager
def scoped(scope: str) -> Iterator[None]:
    """Serve the data of one person only for the duration of the block."""
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)


def is_owner() -> bool:
    return _scope.get() == OWNER_SCOPE


def is_guest() -> bool:
    return (_scope.get() or "").startswith(f"{GUESTS}/")


def guest_email() -> str | None:
    """The guest being served; None for the owner or the command line."""
    return (_scope.get() or "").removeprefix(f"{GUESTS}/") if is_guest() else None


def write_private(path: Path, text: str) -> None:
    """Replace a file at once, readable by its owner only."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
    os.replace(temporary, path)


def data_dir() -> Path:
    """The folder of the person being served."""
    scope = _scope.get()
    if scope == NOBODY:
        raise RuntimeError("nobody is signed in: no data to open")
    return root_dir() if scope is None else root_dir() / scope


def root_dir() -> Path:
    """The data folder of the whole installation: the owner's data and what is shared."""
    value = os.environ.get(ENV_DATA_DIR)
    if not value:
        raise RuntimeError(f"{ENV_DATA_DIR} is not set: data lives outside the repository")
    path = Path(value).expanduser().resolve()
    for parent in (path, *path.parents):
        if (parent / ".git").exists():
            raise RuntimeError(f"{ENV_DATA_DIR} must be outside any git repository")
    return path


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open (and create if needed) the database; default: <data dir>/finance.sqlite."""
    if path is None:
        folder = data_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / "finance.sqlite"
    conn = sqlite3.connect(path)
    prepare(conn)
    return conn


def prepare(conn: sqlite3.Connection) -> None:
    """Settings of a connection, missing tables, and changes since earlier versions."""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring a database of an earlier version up to date."""

    def outdated() -> bool:
        return (
            "accepted_from" not in _columns(conn, "transactions")
            or "turn" not in _columns(conn, "proposals")
            or "birth_date" not in _columns(conn, "children")
            or "bank" not in _columns(conn, "accounts")
        )

    if not outdated():
        return
    conn.execute("BEGIN IMMEDIATE")  # one connection migrates, the others wait then see it done
    with conn:
        if "accepted_from" not in _columns(conn, "transactions"):
            conn.execute("ALTER TABLE transactions ADD COLUMN accepted_from TEXT")
            # accepted proposals used to keep their author as origin
            conn.execute(
                """UPDATE transactions SET accepted_from = category_source, category_source = 'manuel'
                   WHERE category_source IN ('regle', 'llm')"""
            )
        if "turn" not in _columns(conn, "proposals"):
            conn.execute("ALTER TABLE proposals ADD COLUMN turn INTEGER NOT NULL DEFAULT 0")
        if "birth_date" not in _columns(conn, "children"):
            conn.execute("ALTER TABLE children ADD COLUMN birth_date TEXT")
        if "bank" not in _columns(conn, "accounts"):
            conn.execute("ALTER TABLE accounts ADD COLUMN bank TEXT")
