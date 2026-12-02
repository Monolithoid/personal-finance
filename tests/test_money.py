import pytest

from personal_finance.money import format_cents, parse_amount_cents


@pytest.mark.parametrize(
    "text, decimal, cents",
    [
        ("12,30", ",", 1230),
        ("-1 234,56", ",", -123456),
        ("1.234,56", ",", 123456),
        ("-0,05", ",", -5),
        ("", ",", 0),
        ("-12.30", ".", -1230),
        ("1,234.56", ".", 123456),
        ("0.10", ".", 10),
    ],
)
def test_parse_amount(text, decimal, cents):
    assert parse_amount_cents(text, decimal) == cents


def test_no_float_rounding_drift():
    # 0.1 + 0.2 style traps: exact decimal arithmetic only
    assert parse_amount_cents("0,10") + parse_amount_cents("0,20") == 30
    assert parse_amount_cents("1129,99") == 112999


def test_invalid_amount():
    with pytest.raises(ValueError):
        parse_amount_cents("abc")


def test_format_cents():
    assert format_cents(-123456) == "-1234.56"
    assert format_cents(5) == "0.05"


@pytest.mark.parametrize("text", ["1,005", "-0,009", "1.2.3", "12,3,4", "1e3", "NaN", "Infinity", "1.23,45", "12.30"])
def test_malformed_or_sub_cent_amounts_are_rejected(text):
    with pytest.raises(ValueError) as err:
        parse_amount_cents(text, ",")
    assert text not in str(err.value)


def test_point_profile_rejects_comma_decimals():
    with pytest.raises(ValueError):
        parse_amount_cents("-45,3", ".")


def test_ofx_amounts_accept_either_separator():
    from personal_finance.money import parse_amount_auto

    assert parse_amount_auto("-45,30") == -4530
    assert parse_amount_auto("-45.30") == -4530
    assert parse_amount_auto("1,234.56") == 123456
