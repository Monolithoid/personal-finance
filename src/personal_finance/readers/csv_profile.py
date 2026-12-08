"""CSV reader driven by a JSON profile (one profile per bank export layout)."""

from __future__ import annotations

import csv
import io
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from pathlib import Path

from ..models import CARD, CHECKING, RawAccount, RawTransaction
from ..money import parse_amount_cents
from ..store import ENV_DATA_DIR, root_dir

_MASKED_CARD = re.compile(r"[X*]{4,}\w+")
_CURRENCY = re.compile(r"€|EUR")
HEADER_WITHIN = 30  # lines in which the column names must appear


@dataclass(frozen=True)
class Profile:
    name: str
    kind: str
    encoding: str
    delimiter: str
    date_format: str
    decimal_separator: str
    columns: dict[str, str]
    settlement_label_prefixes: tuple[str, ...] = ()
    invert_amounts: bool = False  # the file writes spending as positive amounts
    bank: str = ""  # name given to the accounts imported with this layout


def _files() -> dict:
    """Every known layout by name: the ones shipped, then those the owner put in
    `<data folder>/profiles/` (which win over a shipped one of the same name)."""
    folders = [resources.files("personal_finance").joinpath("profiles")]
    if os.environ.get(ENV_DATA_DIR):
        try:
            folders.append(root_dir() / "profiles")
        except RuntimeError:
            pass  # a refused data folder is reported when the ledger is opened
    return {p.name[:-5]: p for folder in folders if folder.is_dir() for p in folder.iterdir() if p.name.endswith(".json")}


def load_profile(name_or_path: str) -> Profile:
    path = Path(name_or_path)
    source = path if path.suffix == ".json" and path.exists() else _files().get(name_or_path)
    if source is None:
        raise ValueError(f"unknown profile: {name_or_path}")
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
        return Profile(
            name=data["name"],
            kind=data.get("kind", CHECKING),
            encoding=data["encoding"],
            delimiter=data["delimiter"],
            date_format=data["date_format"],
            decimal_separator=data.get("decimal_separator", ","),
            columns=dict(data["columns"]),
            settlement_label_prefixes=tuple(data.get("settlement_label_prefixes", ())),
            invert_amounts=bool(data.get("invert_amounts", False)),
            bank=str(data.get("bank", "")),
        )
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ValueError(f"invalid profile: {path.stem if source is path else name_or_path}") from None


def list_profiles() -> list[str]:
    return sorted(_files())


def usable_profiles() -> list[Profile]:
    found = []
    for name in list_profiles():
        try:
            found.append(load_profile(name))
        except ValueError:
            pass  # a broken file of the owner must not stop the others
    return found


def settlement_prefixes() -> tuple[str, ...]:
    """How the known banks label the debit of a card statement, for files (OFX) that
    carry no layout of their own."""
    return tuple(sorted({prefix for p in usable_profiles() for prefix in p.settlement_label_prefixes}))


def _iso(text: str, fmt: str) -> str:
    return datetime.strptime(text.strip(), fmt).date().isoformat()


def decode(path: Path, encoding: str) -> str:
    """The text of a file; 'auto' tries UTF-8, then the usual Windows encoding."""
    data = Path(path).read_bytes()
    if encoding != "auto":
        return data.decode(encoding)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def rows_of(text: str, delimiter: str) -> list[list[str]]:
    try:
        return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]
    except csv.Error:
        raise ValueError("unreadable CSV file") from None


def header_row(rows: list[list[str]], names) -> int | None:
    """Where the column names are: some banks write a few lines about the account first."""
    return next((i for i, row in enumerate(rows[:HEADER_WITHIN]) if set(names) <= set(row)), None)


def read_csv(path: Path, profile: Profile) -> list[RawAccount]:
    """Read a CSV export. Card exports are split per masked card number."""
    cols = profile.columns
    rows = rows_of(decode(path, profile.encoding), profile.delimiter)
    start = header_row(rows, cols.values())
    if start is None:
        missing = [c for c in cols.values() if c not in (rows[0] if rows else [])]
        raise ValueError(f"CSV does not match profile {profile.name}: {len(missing)} expected column(s) missing")
    header = rows[start]
    groups: dict[str | None, RawAccount] = {}
    for line_no, cells in enumerate(rows[start + 1 :], start=start + 2):
        row = dict(zip(header, cells))
        get = lambda key: row.get(cols[key], "") if key in cols else ""  # noqa: E731
        money = lambda key: parse_amount_cents(_CURRENCY.sub("", get(key)), profile.decimal_separator)  # noqa: E731
        if not get("date"):
            continue
        try:
            # a debit is money going out, whether or not the bank writes the minus sign
            amount = money("amount") - abs(money("debit")) + money("credit")
            tx = RawTransaction(
                date=_iso(get("date"), profile.date_format),
                value_date=_iso(get("value_date"), profile.date_format) if get("value_date") else None,
                label=get("label"),
                amount_cents=-amount if profile.invert_amounts else amount,
                category=get("category") or None,
                subcategory=get("subcategory") or None,
                balance_cents=money("balance") if get("balance") else None,
            )
        except ValueError:
            raise ValueError(f"line {line_no}: invalid date or amount for profile {profile.name}") from None
        ref = None
        if profile.kind == CARD and "card" in cols:
            m = _MASKED_CARD.search(get("card"))
            ref = m.group(0) if m else None
        groups.setdefault(ref, RawAccount(kind=profile.kind, ref=ref, bank=profile.bank or None)).transactions.append(tx)
    return list(groups.values())


def check_balance_chain(transactions: list[RawTransaction]) -> list[str]:
    """Verify 'balance after' values against amounts (file in either date order).

    Only runs when every row carries a balance. Returns warnings; empty = consistent.
    """
    if not transactions or any(t.balance_cents is None for t in transactions):
        return []

    def breaks(seq: list[RawTransaction]) -> int:
        # seq is newest first: balance(newer) - amount(newer) == balance(older)
        return sum(
            1 for newer, older in zip(seq, seq[1:]) if newer.balance_cents - newer.amount_cents != older.balance_cents
        )

    bad = min(breaks(transactions), breaks(transactions[::-1]))
    if bad:
        return [f"{bad} balance discontinuities (partial export or missing operations)"]
    return []
