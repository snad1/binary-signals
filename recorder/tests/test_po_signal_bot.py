"""PocketSignals (Pocket Option's signal bot chat, user id 1385109737): card parsing and Snad's
next-5-minute entry rule. Card texts copied read-only from the chat on 2026-11-30."""
import calendar
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bs.parser import parse_message, _next_mark  # noqa
from bs.store import load_config, channels, parser_cfg  # noqa

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = load_config(os.path.join(os.path.dirname(HERE), "config.yaml"))
PO = "1385109737"

CARD_OTC = "SIGNAL ⬇\n\nAsset: YERUSD_otc\nPayout: 85%\nAccuracy: 86%\nExpiration: M5"
CARD_REAL = "SIGNAL ⬆\n\nAsset: EURJPY\nPayout: 76%\nAccuracy: 90%\nExpiration: M5"
CHATTER = [
    "Welcome to the official Pocket Option Signal Bot service!\nSet the required parameters and open trades "
    "instantly with the help of the bot.",
    "Signal expired",
    "Your trade order in process...",
    "Configure the Signal bot settings to better suit your needs",
]


def T(h, mi, s=0):
    return calendar.timegm((2026, 11, 30, h, mi, s))


def P(text, date):
    return parse_message(text, date, parser_cfg(CFG, PO))


def test_channel_configured_as_bot_chat():
    ch = {c["chat_id"]: c for c in channels(CFG)}[PO]
    assert ch["label"] == "PocketSignals" and ch["format"] == "po_signal_bot" and ch["incoming_only"]
    assert ch["max_mg"] == 0 and ch["expiry_s"] == 300
    assert parser_cfg(CFG, PO)["format"] == "po_signal_bot"
    # other channels keep the generic parser
    assert parser_cfg(CFG, "1940077808")["format"] == ""


def test_next_5min_rule_from_snad():
    assert _next_mark(T(9, 16)) == T(9, 20)
    assert _next_mark(T(9, 19)) == T(9, 20)
    assert _next_mark(T(9, 10)) == T(9, 15)          # never the minute it arrives
    assert _next_mark(T(9, 14, 59) + 0.5) == T(9, 20)  # under 1 s left: too close to place
    assert _next_mark(T(9, 14, 58)) == T(9, 15)


def test_otc_card_parsed_with_aligned_entry():
    r = P(CARD_OTC, T(9, 16, 12))
    assert r["kind"] == "signal" and len(r["signals"]) == 1
    s = r["signals"][0]
    assert s["asset"] == "YERUSD" and s["otc"] and s["direction"] == "PUT"
    assert s["expiry_s"] == 300 and s["entry_utc"] == T(9, 20) and s["mg_entries"] == []
    assert {"entry_aligned_5min", "payout_85", "accuracy_86"} <= set(s["flags"])


def test_real_market_card_call():
    s = P(CARD_REAL, T(8, 24, 3))["signals"][0]
    assert s["asset"] == "EURJPY" and not s["otc"] and s["direction"] == "CALL" and s["entry_utc"] == T(8, 25)


def test_bot_chatter_is_not_a_signal_or_result():
    for text in CHATTER:
        r = P(text, T(8, 0))
        assert r["kind"] == "other" and r["signals"] == [] and r["result"] is None


def test_other_channels_unaffected_by_po_format():
    # A PocketSignals-style card posted in another channel is NOT read with the bot rule.
    r = parse_message(CARD_OTC, T(9, 16), parser_cfg(CFG, "1940077808"))
    assert not any("entry_aligned_5min" in s["flags"] for s in r["signals"])


def test_hyphenated_and_symbol_assets():
    # 2026-11-30 13:23 'Asset: TON-USD_otc' was dropped as chatter because '-' was not allowed.
    s = P("SIGNAL ⬇\n\nAsset: TON-USD_otc\nPayout: 92%\nAccuracy: 88%\nExpiration: M5", T(13, 23, 25))["signals"][0]
    assert s["asset"] == "TON-USD" and s["otc"] and s["direction"] == "PUT" and s["entry_utc"] == T(13, 25)
    s = P("SIGNAL ⬆\n\nAsset: #AAPL_otc\nPayout: 90%\nAccuracy: 80%\nExpiration: M5", T(13, 0, 5))["signals"][0]
    assert s["asset"] == "#AAPL" and s["otc"] and s["direction"] == "CALL"


# Real PocketSignals cards copied read-only from signals.db (2026-12-02/04): Snad set the bot to M1 for a while.
REAL_EXPIRY_CARDS = [
    {
        "text": "SIGNAL ⬆\n\nAsset: GBPAUD_otc\nPayout: 76%\nAccuracy: 85%\nExpiration: M1",
        "date_utc": 1796242076,
        "expiry_s": 60
    },
    {
        "text": "SIGNAL ⬇\n\nAsset: USDARS_otc\nPayout: 71%\nAccuracy: 91%\nExpiration: M1",
        "date_utc": 1796242150,
        "expiry_s": 60
    },
    {
        "text": "SIGNAL ⬇\n\nAsset: CHFJPY\nPayout: 70%\nAccuracy: 89%\nExpiration: M1",
        "date_utc": 1796242151,
        "expiry_s": 60
    },
    {
        "text": "SIGNAL ⬆\n\nAsset: AUDCAD\nPayout: 85%\nAccuracy: 94%\nExpiration: M5",
        "date_utc": 1796395513,
        "expiry_s": 300
    }
]


def test_real_cards_keep_their_own_expiry_and_align_to_it():
    for c in REAL_EXPIRY_CARDS:
        s = P(c["text"], c["date_utc"])["signals"][0]
        assert s["expiry_s"] == c["expiry_s"]
        assert s["entry_utc"] % c["expiry_s"] == 0 and 1 <= s["entry_utc"] - c["date_utc"] <= c["expiry_s"]
        assert "entry_aligned" in s["flags"] and "expiry_defaulted" not in s["flags"]
        assert ("entry_aligned_5min" in s["flags"]) == (c["expiry_s"] == 300)


def test_m1_card_enters_next_minute():
    s = P(CARD_OTC.replace("M5", "M1"), T(9, 16, 12))["signals"][0]
    assert s["expiry_s"] == 60 and s["entry_utc"] == T(9, 17)


def test_every_expiry_unit_and_mark():
    cases = {"S30": (30, T(9, 16, 30)), "M1": (60, T(9, 17)), "M2": (120, T(9, 18)), "M3": (180, T(9, 18)),
             "M5": (300, T(9, 20)), "M15": (900, T(9, 30)), "M30": (1800, T(9, 30)), "H1": (3600, T(10, 0))}
    for code, (sec, entry) in cases.items():
        s = P(CARD_OTC.replace("M5", code), T(9, 16, 12))["signals"][0]
        assert (s["expiry_s"], s["entry_utc"]) == (sec, entry), code


def test_next_mark_edges():
    assert _next_mark(T(9, 38), 120) == T(9, 40)          # even minutes
    assert _next_mark(T(9, 39, 59) + 0.5, 120) == T(9, 42)  # under 1 s left: the mark after
    assert _next_mark(T(9, 17), 180) == T(9, 18)          # multiples of 3 from :00
    assert _next_mark(T(9, 18), 180) == T(9, 21)          # never the mark it arrives on
    assert _next_mark(T(23, 59, 30), 3600) == T(0, 0) + 86400   # next full hour crosses midnight
    assert _next_mark(T(23, 58), 420) == T(0, 0) + 86400  # 7 min does not divide a day: midnight restarts it
