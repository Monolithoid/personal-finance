"""Reader for OFX 1.x (SGML) exports: one RawAccount per statement block."""

from __future__ import annotations

import codecs
import re
from pathlib import Path

from datetime import date

from ..models import CARD, CHECKING, SAVINGS, RawAccount, RawTransaction
from ..money import parse_amount_auto

_STMT = re.compile(r"<(STMTRS|CCSTMTRS)>(.*?)</\1>", re.S)
_TRN = re.compile(r"<STMTTRN>(.*?)</STMTTRN>", re.S)


def _tag(block: str, name: str) -> str:
    m = re.search(rf"<{name}>([^\r\n<]*)", block)
    return m.group(1).strip() if m else ""


def _iso(yyyymmdd: str) -> str:
    d = yyyymmdd[:8]
    try:
        return date(int(d[:4]), int(d[4:6]), int(d[6:8])).isoformat()
    except ValueError:
        raise ValueError("invalid date in OFX file") from None


def _header_encoding(raw: bytes) -> str:
    head = raw[:400]
    m = re.search(rb"CHARSET:([\w-]+)", head)
    if m and m.group(1) != b"NONE":
        name = m.group(1).decode()
        name = "cp" + name if name.isdigit() else name
        try:
            codecs.lookup(name)
            return name
        except LookupError:
            return "cp1252"
    if re.search(rb"ENCODING:UTF-?8", head):
        return "utf-8"
    return "cp1252"


def _balance(body: str) -> tuple[str, int] | None:
    """The ledger balance of a statement; None when absent or unreadable."""
    block = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|$)", body, re.S)
    if not block:
        return None
    amount = _tag(block.group(1), "BALAMT")
    if not amount:  # would be read as zero
        return None
    try:
        return _iso(_tag(block.group(1), "DTASOF")), parse_amount_auto(amount)
    except ValueError:
        return None


def read_ofx(path: Path) -> list[RawAccount]:
    raw = Path(path).read_bytes()
    text = raw.decode(_header_encoding(raw), errors="replace")
    accounts: list[RawAccount] = []
    bank = _tag(text, "ORG") or None  # <FI><ORG>: optional, many banks leave it out
    for m in _STMT.finditer(text):
        body = m.group(2)
        acct_type = _tag(body, "ACCTTYPE").upper()
        if m.group(1) == "CCSTMTRS":
            kind = CARD
        elif acct_type == "SAVINGS":
            kind = SAVINGS
        else:
            kind = CHECKING
        ref = _tag(body, "ACCTID") or None
        acc = RawAccount(kind=kind, ref=ref, bank=bank, balance=None if kind == CARD else _balance(body))
        for t in _TRN.finditer(body):
            blk = t.group(1)
            posted = _tag(blk, "DTPOSTED")
            if not posted:
                continue
            user = _tag(blk, "DTUSER")
            acc.transactions.append(
                RawTransaction(
                    date=_iso(posted),
                    value_date=_iso(user) if user else None,
                    label=_tag(blk, "NAME") or _tag(blk, "MEMO"),
                    amount_cents=parse_amount_auto(_tag(blk, "TRNAMT")),
                    fitid=_tag(blk, "FITID") or None,
                )
            )
        accounts.append(acc)
    return accounts
