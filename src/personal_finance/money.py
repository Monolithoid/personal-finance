"""Exact money handling: amounts are integer cents, never floats."""

from __future__ import annotations

import re
from decimal import Decimal

_SPACES = re.compile(r"[\s\u00a0\u202f]")
# 1234,56 | 1.234,56 | -12 | (thousands groups must be exactly 3 digits)
_COMMA = re.compile(r"^[+-]?(\d+|\d{1,3}(\.\d{3})+)(,\d+)?$")
_POINT = re.compile(r"^[+-]?(\d+|\d{1,3}(,\d{3})+)(\.\d+)?$")


def parse_amount_cents(text: str, decimal_separator: str = ",") -> int:
    """Parse '1 234,56' / '-12.30' / '' into integer cents (empty -> 0).

    Raises ValueError (without echoing the value) on anything malformed, including
    amounts with fractions of a cent.
    """
    s = _SPACES.sub("", text or "")
    if not s:
        return 0
    if decimal_separator == ",":
        if not _COMMA.match(s):
            raise ValueError("invalid amount")
        s = s.replace(".", "").replace(",", ".")
    else:
        if not _POINT.match(s):
            raise ValueError("invalid amount")
        s = s.replace(",", "")
    cents = Decimal(s) * 100
    if cents != cents.to_integral_value():
        raise ValueError("amount has fractions of a cent")
    return int(cents)


def parse_amount_auto(text: str) -> int:
    """For formats whose decimal separator varies (some OFX exports use a comma)."""
    s = _SPACES.sub("", text or "")
    if "," in s and "." not in s:
        return parse_amount_cents(s, ",")
    return parse_amount_cents(s, ".")


def format_cents(cents: int) -> str:
    """Format cents as '-1234.56' (for display only)."""
    sign = "-" if cents < 0 else ""
    q, r = divmod(abs(cents), 100)
    return f"{sign}{q}.{r:02d}"
