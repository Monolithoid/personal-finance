"""CSV reader driven by a JSON profile (one profile per bank export layout)."""

from __future__ import annotations

import csv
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
    title: str = ""  # shown to the owner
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
            title=data.get("title", ""),
            bank=str(data.get("bank", "")),
        )
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ValueError(f"invalid profile: {path.stem if source is path else name_or_path}") from None


def list_profiles() -> list[str]:
    return sorted(_files())


def _usable() -> list[Profile]:
    found = []
    for name in list_profiles():
        try:
            found.append(load_profile(name))
        except ValueError:
            pass  # a broken file of the owner must not stop the others
    return found


def profile_titles() -> dict[str, str]:
    return {name: name for name in list_profiles()} | {p.name: p.title or p.name for p in _usable()}


def settlement_prefixes() -> tuple[str, ...]:
    """How the known banks label the debit of a card statement, for files (OFX) that
    carry no layout of their own."""
    return tuple(sorted({prefix for p in _usable() for prefix in p.settlement_label_prefixes}))


def _iso(text: str, fmt: str) -> str:
    return datetime.strptime(text.strip(), fmt).date().isoformat()


def read_csv(path: Path, profile: Profile) -> list[RawAccount]:
    """Read a CSV export. Card exports are split per masked card number."""
    cols = profile.columns
    with open(path, encoding=profile.encoding, newline="") as fh:
        reader = csv.DictReader(fh, delimiter=profile.delimiter)
        missing = [c for c in cols.values() if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(
                f"CSV does not match profile {profile.name}: {len(missing)} expected column(s) missing"
            )
        groups: dict[str | None, RawAccount] = {}
        for line_no, row in enumerate(reader, start=2):
            get = lambda key: (row.get(cols[key]) or "").strip() if key in cols else ""  # noqa: E731
            if not get("date"):
                continue
            try:
                amount = parse_amount_cents(get("debit"), profile.decimal_separator) + parse_amount_cents(
                    get("credit"), profile.decimal_separator
                )
                balance_raw = get("balance")
                tx = RawTransaction(
                    date=_iso(get("date"), profile.date_format),
                    value_date=_iso(get("value_date"), profile.date_format) if get("value_date") else None,
                    label=get("label"),
                    amount_cents=amount,
                    category=get("category") or None,
                    subcategory=get("subcategory") or None,
                    balance_cents=parse_amount_cents(balance_raw, profile.decimal_separator)
                    if balance_raw
                    else None,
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
