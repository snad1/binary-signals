"""Multi-channel tests on REAL SAMPLES (tests/real_samples.json: copied read-only from Snad's channels
on 2026-11-28, not synthetic) + same-channel result matching, dedupe, recap re-posts, config compat."""
import calendar
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bs import pipeline, claims  # noqa
from bs.parser import parse_message  # noqa
from bs.store import load_config, connect, Events, channels, parser_cfg, bare_id, channel_for  # noqa

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = load_config(os.path.join(os.path.dirname(HERE), "config.yaml"))
REAL = json.load(open(os.path.join(HERE, "real_samples.json")))["channels"]
MAGIC, SMART, LOREN, TYL = "1940077808", "3180705668", "2074799242", "3669697680"


def msg(peer, mid):
    for m in REAL[peer]["messages"]:
        if m["id"] == mid:
            return m
    raise KeyError(mid)


def P(chat, text, date):
    return parse_message(text, date, parser_cfg(CFG, chat))


def U(y, mo, d, h, mi):
    return calendar.timegm((y, mo, d, h, mi, 0))


# ---------------- config ----------------
def test_channels_config_has_four_with_settings():
    ch = {c["chat_id"]: c for c in channels(CFG)}
    assert set(ch) == {TYL, MAGIC, SMART, LOREN, "1385109737"}
    assert ch[MAGIC]["tz"] == "UTC-3" and ch[MAGIC]["max_mg"] == 2 and ch[MAGIC]["unmarked_otc"] == "weekend"
    assert ch[LOREN]["tz"] == "UTC+0" and ch[TYL]["tz"] == "UTC-4" and ch[SMART]["max_mg"] == 3
    assert parser_cfg(CFG, MAGIC)["default_tz"] == "UTC-3" and parser_cfg(CFG, "999")["default_tz"] == CFG["parser"]["default_tz"]


def test_backward_compat_single_channel():
    old = {k: v for k, v in CFG.items() if k != "channels"}
    ch = channels(old)
    assert len(ch) == 1 and ch[0]["chat_id"] == TYL and ch[0]["tz"] == CFG["parser"]["default_tz"]
    assert bare_id(-1003669697680) == TYL and bare_id("3669697680") == TYL


# ---------------- Magic Trader (REAL) ----------------
def test_magic_signal_real():
    m = msg("-1001940077808", 94834)     # 'GBP/CAD; 01:30; PUT 🟥 / 🕐 TIME TO 01:35 / 1st GALE ... 2nd GALE'
    r = P(MAGIC, m["text"], m["date_utc"])
    assert r["kind"] == "signal" and len(r["signals"]) == 1
    s = r["signals"][0]
    assert (s["asset"], s["direction"], s["expiry_s"]) == ("GBPCAD", "PUT", 300)
    assert s["entry_utc"] == U(2026, 11, 28, 4, 30)          # 01:30 UTC-3
    assert s["mg_entries"] == [U(2026, 11, 28, 4, 35), U(2026, 11, 28, 4, 40)]
    assert s["otc"] and "otc_assumed" in s["flags"]          # Saturday, no 'OTC' written


def test_magic_weekday_unmarked_is_real_market():
    r = P(MAGIC, "NZD/USD; 10:00; PUT 🟥\n\n🕐 TIME TO 10:05\n\n1st GALE — TIME TO 10:10\n2nd GALE —> TIME TO 10:15",
          U(2026, 11, 25, 12, 58))      # Wednesday (format = REAL sample, pair/time changed)
    s = r["signals"][0]
    assert not s["otc"] and s["entry_utc"] == U(2026, 11, 25, 13, 0)


def test_magic_results_real():
    assert P(MAGIC, msg("-1001940077808", 94845)["text"], 0)["result"] == {"claim": "WIN", "step": 0, "asset": None}
    r = P(MAGIC, msg("-1001940077808", 94836)["text"], 0)["result"]     # 'WIN WITH GALE ✅' (level not said)
    assert r["claim"] == "WIN" and r["step"] is None
    r = P(MAGIC, msg("-1001940077808", 93655)["text"], 0)                 # '❌ Folks. We're continuing...'
    assert r["kind"] == "result" and r["result"]["claim"] == "LOSS"


def test_magic_report_and_promo_not_signals_or_results():
    m = msg("-1001940077808", 94837)      # Operations Report with 'GBP/JPY;00:30;PUT->GAIN✅' lines
    assert P(MAGIC, m["text"], m["date_utc"])["kind"] == "summary"
    m = msg("-1001940077808", 94838)      # 'Who profited in this WIM STREAK? ✅💚 ...'
    assert P(MAGIC, m["text"], m["date_utc"])["kind"] != "result"
    m = msg("-1001940077808", 94891)      # '16 CONSECUTIVE WINS ON THIS BEAUTIFUL SATURDAY! ...'
    assert P(MAGIC, m["text"], m["date_utc"])["kind"] != "result"


# ---------------- Evelyn Smart Trades (REAL) ----------------
def test_smart_signal_and_results_real():
    m = msg("-1003180705668", 27702)      # OMR/CNY OTC card (CNY pair must parse)
    s = P(SMART, m["text"], m["date_utc"])["signals"][0]
    assert s["asset"] == "OMRCNY" and s["otc"] and s["direction"] == "PUT" and s["expiry_s"] == 300
    assert len(s["mg_entries"]) == 3 and "posted_after_entry" in s["flags"]   # recap posted hours later
    assert P(SMART, msg("-1003180705668", 27703)["text"], 0)["result"]["step"] == 3   # '✅WIN³ ... Martingale 3'
    assert P(SMART, msg("-1003180705668", 27700)["text"], 0)["result"]["step"] == 0   # DIRECT WIN
    assert P(SMART, msg("-1003180705668", 26987)["text"], 0)["result"]["claim"] == "LOSS"


def test_smart_report_and_session_notice_real():
    assert P(SMART, msg("-1003180705668", 27708)["text"], 0)["kind"] == "summary"    # 🧾 REPORT
    assert P(SMART, msg("-1003180705668", 27712)["text"], 0)["kind"] == "summary"    # COPY TRADING REPORT
    r = P(SMART, msg("-1003180705668", 27715)["text"], 0)                             # SESSION ✅ STARTED
    assert r["kind"] not in ("result", "signal")
    assert P(SMART, msg("-1003180705668", 27713)["text"], 0)["kind"] != "result"      # ATTENTION ... ✅ ad


# ---------------- Lorenzo Free (REAL) ----------------
def test_lorenzo_signal_results_real():
    m = msg("-1002074799242", 140381)
    s = P(LOREN, m["text"], m["date_utc"])["signals"][0]
    assert (s["asset"], s["direction"], s["entry_utc"]) == ("USDJPY", "CALL", U(2026, 11, 28, 6, 5))  # UTC+0
    assert s["mg_entries"] == [U(2026, 11, 28, 6, 10), U(2026, 11, 28, 6, 15), U(2026, 11, 28, 6, 20)]
    assert P(LOREN, msg("-1002074799242", 140382)["text"], 0)["result"]["step"] == 1
    assert P(LOREN, "✅ WIN ✅ - Direct victory.", 0)["result"] == {"claim": "WIN", "step": 0, "asset": None}
    assert P(LOREN, msg("-1002074799242", 138502)["text"], 0)["result"]["claim"] == "LOSS"
    assert P(LOREN, msg("-1002074799242", 139226)["text"], 0)["result"]["claim"] == "CANCEL"
    assert P(LOREN, msg("-1002074799242", 140396)["text"], 0)["kind"] == "summary"   # VIP SESSION REPORT


def test_lorenzo_result_appended_to_signal_real():
    m = msg("-1002074799242", 139193)     # card edited later: '━━━━ / ✅ WIN¹ ✅ - Victory in Martingale 1.'
    r = P(LOREN, m["text"], m["date_utc"])
    assert r["kind"] == "signal" and r["result"]["claim"] == "WIN" and r["result"]["step"] == 1


# ---------------- pipeline: per-channel matching ----------------
def _db():
    d = tempfile.mkdtemp()
    return connect(os.path.join(d, "t.db")), Events(os.path.join(d, "e.jsonl"))


def test_results_attach_only_to_same_channel():
    con, ev = _db()
    card = msg("-1002074799242", 140414)
    pipeline.ingest(con, ev, CFG, LOREN, card["id"], card["date_utc"], card["text"])
    # a result in ANOTHER channel a few minutes later must not touch Lorenzo's signal
    pipeline.ingest(con, ev, CFG, MAGIC, 1, card["date_utc"] + 900, "DIRECT WIN ✅")
    s = con.execute("SELECT * FROM signals WHERE chat_id=?", (LOREN,)).fetchone()
    assert s["claimed"] is None
    res = msg("-1002074799242", 140416)
    pipeline.ingest(con, ev, CFG, LOREN, res["id"], res["date_utc"], res["text"])
    s = con.execute("SELECT * FROM signals WHERE chat_id=?", (LOREN,)).fetchone()
    assert (s["claimed"], s["claimed_step"], s["claimed_msg_id"]) == ("WIN", 2, 140416)


def test_duplicate_restated_signal_and_duplicate_result():
    con, ev = _db()
    for mid in (140414, 140415):          # card + 'get ready family' reply re-stating the same signal
        m = msg("-1002074799242", mid)
        pipeline.ingest(con, ev, CFG, LOREN, m["id"], m["date_utc"], m["text"], reply_to=m["reply_to"])
    assert con.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1
    m = msg("-1002074799242", 140416)
    pipeline.ingest(con, ev, CFG, LOREN, m["id"], m["date_utc"], m["text"])
    pipeline.ingest(con, ev, CFG, LOREN, m["id"] + 50, m["date_utc"] + 60, "✅ WIN ✅ - Direct victory.")
    s = con.execute("SELECT * FROM signals").fetchone()
    assert s["claimed_msg_id"] == 140416 and s["claimed_step"] == 2   # second post did not overwrite


def test_recap_repost_shifts_future_entry_back_one_day():
    con, ev = _db()
    # REAL pattern (Evelyn channels): card + result posted in the same second, hours after the trade.
    # Posted 08:03 UTC, 'Entry at 15:30' (UTC-4) -> nearest is today 19:30 UTC (future) -> must become yesterday.
    t = U(2026, 11, 25, 8, 3)
    card = ("📊 🇦🇺 AUD/USD 🇺🇸 OTC\n🕘 Expiration 5M\n⏺ Entry at 15:30\n🟩 BUY\n\n🔽 Martingale levels \n"
            "1️⃣ level At 15:35\n2️⃣ level At 15:40\n3️⃣ level At 15:45")
    pipeline.ingest(con, ev, CFG, SMART, 27481, t, card)
    pipeline.ingest(con, ev, CFG, SMART, 27482, t, "✅WIN² ✅ - Victory in Martingale 2")
    s = con.execute("SELECT * FROM signals").fetchone()
    assert s["entry_utc"] == U(2026, 11, 24, 19, 30) and s["claimed_step"] == 2
    assert "day_shifted_by_result" in json.loads(s["flags"])


def test_replay_all_real_samples_and_claims_sections():
    con, ev = _db()
    for peer, v in REAL.items():
        for m in v["messages"]:
            pipeline.ingest(con, ev, CFG, bare_id(peer), m["id"], m["date_utc"], m["text"], reply_to=m["reply_to"])
    for peer in REAL:
        cid = bare_id(peer)
        n = con.execute("SELECT COUNT(*) FROM signals WHERE chat_id=?", (cid,)).fetchone()[0]
        assert n >= 4, (peer, n)
        # every claimed signal's result message is from the same channel
        bad = con.execute("SELECT COUNT(*) FROM signals s WHERE s.chat_id=? AND s.claimed_msg_id IS NOT NULL AND NOT EXISTS "
                          "(SELECT 1 FROM messages m WHERE m.chat_id=s.chat_id AND m.msg_id=s.claimed_msg_id)", (cid,)).fetchone()[0]
        assert bad == 0
        seqs, info = claims.load(con, cid, channel_for(CFG, cid), days=10000, now=1795900000)
        st = claims.stats(seqs, info)
        txt = "\n".join(claims.section(v["label"], st))
        assert "1st-entry win" in txt and "levels" in txt
    # no report/summary line was turned into a signal
    assert con.execute("SELECT COUNT(*) FROM messages WHERE kind='signal' AND text LIKE '%REPORT%'").fetchone()[0] == 0


def test_martingale_math():
    assert abs(claims.full_loss(3) - 18.2) < 0.1
    assert claims.break_even_seq(7) > 0.99
    lo, hi = claims.wilson(50, 100)
    assert 0.40 < lo < 0.41 and 0.59 < hi < 0.60
