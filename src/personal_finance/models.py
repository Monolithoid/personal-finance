"""Plain data carried between readers, importer and storage."""

from __future__ import annotations

from dataclasses import dataclass, field

CHECKING = "checking"
CARD = "card"
SAVINGS = "savings"


@dataclass(frozen=True)
class RawTransaction:
    """One operation as read from an export (amounts in cents, debit < 0)."""

    date: str  # ISO yyyy-mm-dd
    label: str
    amount_cents: int
    value_date: str | None = None
    fitid: str | None = None
    category: str | None = None
    subcategory: str | None = None
    balance_cents: int | None = None  # balance after the operation, when exported


@dataclass
class RawAccount:
    """A group of operations belonging to one account (or one card)."""

    kind: str  # CHECKING | CARD
    ref: str | None  # bank reference: private, never logged
    transactions: list[RawTransaction] = field(default_factory=list)
    bank: str | None = None  # name of the bank, when the export says it
    balance: tuple[str, int] | None = None  # (date, cents) the export gives for the account


@dataclass
class ImportResult:
    inserted: int = 0
    merged: int = 0  # already known: enriched, not duplicated
    internal: int = 0  # flagged as internal (card settlement)
    warnings: list[str] = field(default_factory=list)

    learned: dict[str, str] = field(default_factory=dict)  # columns of a layout just learned

    def add(self, other: ImportResult) -> None:
        self.inserted += other.inserted
        self.merged += other.merged
        self.internal += other.internal
        self.warnings.extend(other.warnings)
