"""One file holding everything, to keep elsewhere, and putting it back.

The file is the SQLite ledger as it is: **not encrypted**, bank references included.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from .store import connect, prepare

MAGIC = b"SQLite format 3\x00"
PREVIOUS = "before-restore.sqlite"


def dump(conn: sqlite3.Connection) -> bytes:
    return conn.serialize()


def _tables(conn: sqlite3.Connection) -> dict[str, set[str]]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {n: {r[0] for r in conn.execute("SELECT name FROM pragma_table_info(?)", (n,))} for n in names}


def _load(content: bytes) -> sqlite3.Connection:
    """The backup, checked and brought up to date, in memory. ValueError if it is not one."""
    refused = ValueError("this file is not a backup of this tool")
    if not content.startswith(MAGIC):
        raise refused
    copy = sqlite3.connect(":memory:")
    try:
        copy.deserialize(content)
        with closing(connect(":memory:")) as empty:
            expected = _tables(empty)
        kinds = {r[0] for r in copy.execute("SELECT type FROM sqlite_master")}
        found = set(_tables(copy))
        if kinds - {"table", "index"} or not {"accounts", "transactions", "imports"} <= found <= set(expected):
            raise refused
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise refused
        prepare(copy)  # a backup of an earlier version
        if _tables(copy) != expected or copy.execute("PRAGMA foreign_key_check").fetchone():
            raise refused
    except (sqlite3.Error, ValueError):
        copy.close()
        raise refused from None
    return copy


def restore(conn: sqlite3.Connection, content: bytes, folder: Path) -> int:
    """Replace the whole ledger by the backup; what it replaces is kept in `folder`.
    Returns the number of operations now held. Nothing changes if the file is refused."""
    with closing(_load(content)) as copy:
        with closing(sqlite3.connect(folder / PREVIOUS)) as previous:
            conn.backup(previous)
        copy.backup(conn)
    return conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
