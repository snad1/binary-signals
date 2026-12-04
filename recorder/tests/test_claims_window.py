"""claims.load window: `since`/`until` (used by the dashboard's date ranges) and the default last-N-days window,
which the daily report scripts use, unchanged."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bs import claims  # noqa
from bs.store import connect  # noqa

NOW = 1_800_000_000
DAY = 86400
CHAN = {"tz": "UTC+0", "max_mg": 3, "expiry_s": 300}


def _db():
    d = tempfile.mkdtemp()
    con = connect(os.path.join(d, "signals.db"))
    for i in range(10):
        entry = NOW - (10 - i) * DAY
        con.execute("INSERT INTO messages(chat_id,msg_id,date_utc,text,kind) VALUES ('7',?,?,'x','signal')",
                    (i, entry - 60))
        mid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        con.execute("INSERT INTO signals(message_id,chat_id,msg_id,idx,asset,source,direction,expiry_s,entry_utc,"
                    "mg_entries,flags,claimed,claimed_step) VALUES (?,'7',?,0,'EURUSD','real','CALL',300,?,?,?,"
                    "'WIN',0)", (mid, i, entry, json.dumps([]), json.dumps([])))
    con.commit()
    return con


def test_default_window_is_the_last_n_days():
    seqs, info = claims.load(_db(), "7", CHAN, 5, now=NOW)
    assert len(seqs) == 5 and abs(info["span_days"] - 5) < 1e-9


def test_since_and_until_select_a_past_window():
    con = _db()
    seqs, info = claims.load(con, "7", CHAN, 0, now=NOW, since=NOW - 8 * DAY, until=NOW - 5 * DAY)
    assert [s["entry"] for s in seqs] == [NOW - 8 * DAY, NOW - 7 * DAY, NOW - 6 * DAY]
    assert abs(info["span_days"] - 3) < 1e-9
    assert abs(claims.stats(seqs, info)["per_day"] - 1.0) < 1e-9


def test_since_zero_is_all_time_from_the_first_message():
    seqs, info = claims.load(_db(), "7", CHAN, 0, now=NOW, since=0)
    assert len(seqs) == 10 and abs(info["span_days"] - (10 * DAY + 60) / DAY) < 1e-9
