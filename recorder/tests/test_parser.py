"""Parser unit tests.

ALL MESSAGES BELOW ARE SAMPLES written by us to mimic formats commonly seen in public
binary-options signal channels (English, Portuguese 'gale/entrada' lists, emoji cards,
OTC pairs, result posts). They are NOT copied from Snad's private channel.
"""
import calendar
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bs.store import load_config  # noqa
from bs.parser import parse_message  # noqa

CFG = load_config(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml"))["parser"]
CFG = {**CFG, "default_tz": "UTC+0"}  # tests pin UTC+0; the live channel uses UTC-4 in config.yaml
MSG = calendar.timegm((2026, 11, 20, 14, 1, 0))  # message posted 14:01:00 UTC


def U(h, m, s=0, day=20):
    return calendar.timegm((2026, 11, day, h, m, s))


def one(text, date=MSG):
    r = parse_message(text, date, CFG)
    assert r["kind"] == "signal", r
    assert len(r["signals"]) == 1, r
    return r["signals"][0]


def test_01_card_with_mg_times():  # SAMPLE
    s = one("🔔 NEW SIGNAL 🔔\n💹 EUR/USD\n⏰ Entry: 14:05\n⌛ Expiry: 5 min\n🔴 PUT\n"
            "🔁 Martingale 1: 14:10\n🔁 Martingale 2: 14:15")
    assert (s["asset"], s["direction"], s["expiry_s"], s["entry_utc"]) == ("EURUSD", "PUT", 300, U(14, 5))
    assert s["mg_entries"] == [U(14, 10), U(14, 15)] and not s["otc"]


def test_02_one_liner_if_loss():  # SAMPLE (the format in the task brief)
    s = one("EUR/USD PUT 5 min, entry 14:05, if loss Martingale 1 at 14:10")
    assert (s["asset"], s["direction"], s["expiry_s"], s["entry_utc"]) == ("EURUSD", "PUT", 300, U(14, 5))
    assert s["mg_entries"] == [U(14, 10)]


def test_03_timezone_utc_minus_3():  # SAMPLE (Brazil-style channels)
    s = one("📊 BTC/USDT 🟢 CALL ⏱ 1 min | Entry 11:04 (UTC-3)")
    assert s["asset"] == "BTCUSDT" and s["direction"] == "CALL" and s["expiry_s"] == 60
    assert s["entry_utc"] == U(14, 4) and s["tz"].startswith("UTC-3")


def test_04_otc_pair():  # SAMPLE
    s = one("GBP/JPY OTC | DOWN | 3 min | 14:20")
    assert s["otc"] and s["asset"] == "GBPJPY" and s["direction"] == "PUT" and s["expiry_s"] == 180


def test_05_portuguese_gale():  # SAMPLE
    s = one("🇪🇺🇺🇸 EUR/USD 🔼 COMPRA 2M\nentrada 14:06\ngale 1 14:08\ngale 2 14:10")
    assert s["direction"] == "CALL" and s["expiry_s"] == 120 and s["entry_utc"] == U(14, 6)
    assert s["mg_entries"] == [U(14, 8), U(14, 10)]


def test_06_seconds_expiry_with_seconds_time():  # SAMPLE
    s = one("XAUUSD — UP ⬆️ — Expiration: 60 seconds — Time: 14:02:30 UTC+0")
    assert s["asset"] == "XAUUSD" and s["direction"] == "CALL" and s["expiry_s"] == 60
    assert s["entry_utc"] == U(14, 2, 30)


def test_07_mg_steps_without_times():  # SAMPLE: MG times derived from expiry
    s = one("PAIR: ETH/USD\nDIRECTION: SELL\nTIME: 14:45\nEXPIRY: M2\nMG: up to 2 steps")
    assert s["asset"] == "ETHUSD" and s["direction"] == "PUT" and s["expiry_s"] == 120
    assert s["mg_entries"] == [U(14, 47), U(14, 49)]


def test_08_list_format_semicolons():  # SAMPLE: daily list, several signals in one message
    r = parse_message("📋 LISTA M5 - UTC-3\nM5;EURUSD;11:05;PUT\nM5;GBPUSD;11:20;CALL\nM5;USDJPY;11:35;PUT\n"
                      "⚠️ Até 1 gale", MSG, CFG)
    assert r["kind"] == "signal" and len(r["signals"]) == 3
    a = r["signals"][0]
    assert (a["asset"], a["direction"], a["expiry_s"], a["entry_utc"]) == ("EURUSD", "PUT", 300, U(14, 5))
    assert a["mg_entries"] == [U(14, 10)]
    assert [x["asset"] for x in r["signals"]] == ["EURUSD", "GBPUSD", "USDJPY"]


def test_09_absolute_expiry_time_and_ist():  # SAMPLE (Indian channel style)
    s = one("🚀 SIGNAL\nAsset: GBP/USD\nBuy ⬆️\nStart: 19:35 IST\nExpiry time: 19:40")
    assert s["direction"] == "CALL" and s["expiry_s"] == 300 and s["entry_utc"] == U(14, 5)


def test_10_results():  # SAMPLES
    cases = {
        "WIN ✅": ("WIN", 0), "✅ MG1 WIN": ("WIN", 1), "WIN in Martingale 2 ✅✅": ("WIN", 2),
        "LOSS ❌": ("LOSS", None), "❌ Loss, see you next signal": ("LOSS", None),
        "🔄 DOJI – refund": ("TIE", None), "EUR/USD ✅ WIN direct": ("WIN", 0),
        "✅ G1": ("WIN", 1), "❌ first entry, ✅ win on gale 1": ("WIN", 1),
    }
    for txt, (claim, step) in cases.items():
        r = parse_message(txt, MSG, CFG)
        assert r["kind"] == "result", (txt, r)
        assert (r["result"]["claim"], r["result"]["step"]) == (claim, step), (txt, r)
    assert parse_message("EUR/USD ✅ WIN direct", MSG, CFG)["result"]["asset"] == "EURUSD"


def test_11_summary_and_noise_not_dropped():  # SAMPLES
    assert parse_message("📊 Today's results: 8 WIN ✅ 2 LOSS ❌ 🔥", MSG, CFG)["kind"] == "summary"
    r = parse_message("Good morning traders 🚀 register with my link and get 50% bonus!", MSG, CFG)
    assert r["kind"] == "other"
    r = parse_message("EUR/USD PUT get ready…", MSG, CFG)   # incomplete -> unparsed, logged
    assert r["kind"] == "unparsed" and "time" in r["note"]


def test_12_posted_after_entry_flag_and_day_rollover():  # SAMPLE
    s = one("USD/CAD CALL 1 min entry 13:58", date=MSG)  # posted 3 min after entry
    assert "posted_after_entry" in s["flags"]
    late = calendar.timegm((2026, 11, 20, 23, 58, 0))
    s = one("AUD/USD PUT 5 min entry 00:05", date=late)  # next day
    assert s["entry_utc"] == U(0, 5, day=21)


def test_13_default_tz_flag_and_btcusdt_no_slash():  # SAMPLE
    s = one("BTCUSDT 📉 PUT M3 14:09")
    assert s["asset"] == "BTCUSDT" and s["direction"] == "PUT" and s["expiry_s"] == 180
    assert "tz_defaulted" in s["flags"] and s["entry_utc"] == U(14, 9)


def test_14_up_to_not_direction():  # SAMPLE: 'up to' must not be read as CALL
    s = one("EUR/GBP\nSELL 🔽\n14:15\n5 minutes\nup to 1 martingale")
    assert s["direction"] == "PUT" and s["mg_entries"] == [U(14, 20)]


def test_15_otc_list_line():  # SAMPLE
    r = parse_message("14:05;EURUSD-OTC;CALL;M1\n14:10;BTCUSD;PUT;M1", MSG, CFG)
    assert r["kind"] == "signal" and len(r["signals"]) == 2
    assert r["signals"][0]["otc"] and not r["signals"][1]["otc"]
    assert r["signals"][0]["expiry_s"] == 60
