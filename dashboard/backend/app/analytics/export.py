"""CSV export of the ladders and orders in a range (Epic 7.6), scoped like every other figure."""
import csv
import io
from collections.abc import Iterable

LADDER_COLUMNS = ("account_id", "id", "signal_id", "channel", "chat_id", "asset", "direction", "status",
                  "final_level", "pnl", "payout_pct", "channel_entry_utc", "aligned_entry_utc", "seen_utc",
                  "created_utc", "started_utc", "ended_utc", "note", "signal_direction", "reversed", "instant",
                  "scheduled_entry_utc", "placed_utc", "seen_to_place_s", "schedule_to_place_s")
ORDER_COLUMNS = ("account_id", "id", "ladder_id", "level", "attempt", "stake", "payout_pct", "status", "open_utc",
                 "expected_close_utc", "close_utc", "result", "pnl", "balance_before", "note")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(v):
    """Text that a spreadsheet would run as a formula gets a leading quote; numbers stay numbers."""
    if isinstance(v, str) and v.startswith(_FORMULA_START):
        return "'" + v
    return "" if v is None else v


def to_csv(rows: Iterable[dict], columns: tuple[str, ...]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for r in rows:
        w.writerow([_cell(r.get(c)) for c in columns])
    return buf.getvalue()
