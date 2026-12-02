"""Parse the from/to query values: UTC epoch seconds (or milliseconds) or ISO 8601."""
from datetime import UTC, datetime

MS_THRESHOLD = 100_000_000_000  # an epoch above this is in milliseconds (year 5138 in seconds)


class BadInstant(ValueError):
    """The value is neither an epoch number nor an ISO 8601 date-time."""


def parse_instant(value: str | None) -> float | None:
    """'1764633600', '1764633600000', '2026-12-02', '2026-12-02T07:00:00Z' -> UTC epoch seconds. Naive ISO is UTC."""
    if value is None or value.strip() == "":
        return None
    s = value.strip()
    try:
        x = float(s)
    except ValueError:
        pass
    else:
        return x / 1000.0 if abs(x) >= MS_THRESHOLD else x
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as e:
        raise BadInstant(value) from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()
