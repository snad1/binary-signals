"""The single source of "now" for auth code, so tests can move time forward by patching `clock.now`."""
from datetime import UTC, datetime


def now() -> datetime:
    return datetime.now(UTC)
