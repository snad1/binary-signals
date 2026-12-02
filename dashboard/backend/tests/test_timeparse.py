import pytest

from app.timeparse import BadInstant, parse_instant


@pytest.mark.parametrize("value,expected", [
    (None, None), ("", None), ("1800000000", 1800000000.0), ("1800000000.5", 1800000000.5),
    ("1800000000000", 1800000000.0), ("2027-01-15T08:00:00Z", 1800000000.0),
    ("2027-01-15T09:00:00+01:00", 1800000000.0), ("2027-01-15T08:00:00", 1800000000.0),
    ("2027-01-15", 1800000000.0 - 8 * 3600),
])
def test_parse_instant(value, expected):
    assert parse_instant(value) == expected


@pytest.mark.parametrize("value", ["today", "2027-02-30", "12:00"])
def test_parse_instant_rejects(value):
    with pytest.raises(BadInstant):
        parse_instant(value)
