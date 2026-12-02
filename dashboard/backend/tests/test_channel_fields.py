"""Channel field rules without a database: link/id normalisation to the recorder's bare id, timezone checks,
templates, and the onboarding preview run through the recorder's own parser on REAL sample texts
(recorder/tests/real_samples.json, copied read-only from Snad's channels)."""
import json
import os
from datetime import UTC, datetime

import pytest
import yaml

from app.channels import fields, parsing
from app.channels.fields import BadField, Target

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
RECORDER_CONFIG = os.path.join(REPO, "recorder", "config.yaml")
REAL = json.load(open(os.path.join(REPO, "recorder", "tests", "real_samples.json")))["channels"]
PO_CARD = "SIGNAL \u2b07\n\nAsset: YERUSD_otc\nPayout: 85%\nAccuracy: 86%\nExpiration: M5"   # test_po_signal_bot.py


def real(peer, mid):
    m = next(m for m in REAL[peer]["messages"] if m["id"] == mid)
    return m["text"], datetime.fromtimestamp(m["date_utc"], UTC)


def ch(**over):
    base = {"tz": "UTC+0", "format": "generic", "templates": [], "expiry_s": 300, "max_mg": 3,
            "unmarked_otc": "never"}
    return {**base, **over}


@pytest.mark.parametrize("raw,peer,chat_id", [
    ("https://t.me/c/1940077808/94834", "-1001940077808", "1940077808"),
    ("t.me/c/3669697680", "-1003669697680", "3669697680"),
    ("-1003669697680", "-1003669697680", "3669697680"),
    ("  -1002074799242 ", "-1002074799242", "2074799242"),
    ("1385109737", "1385109737", "1385109737"),
    ("-123456", "-123456", "123456"),
    ("@MagicTraderSignals", "@magictradersignals", None),
    ("https://t.me/MagicTraderSignals", "@magictradersignals", None),
    ("http://telegram.me/s/some_channel/12?single", "@some_channel", None),
    ("PocketSignalsBot", "@pocketsignalsbot", None),
])
def test_link_and_id_normalised_to_recorder_bare_id(raw, peer, chat_id):
    assert fields.parse_target(raw) == Target(peer=peer, chat_id=chat_id)


def test_bare_ids_match_the_recorder_and_the_bot():
    from po_demo.config import bare_id
    for raw in ("-1003669697680", "-1001940077808", "1385109737", "t.me/c/3180705668"):
        t = fields.parse_target(raw)
        assert t.chat_id == bare_id(t.peer)


@pytest.mark.parametrize("raw", ["", "   ", "t.me/+AbCdEf123", "https://t.me/joinchat/AAAA", "t.me/c/abc", "t.me/",
                                 "@ab", "Magic Trader", "0", "t.me/c/" + "9" * 30])
def test_bad_links_refused(raw):
    with pytest.raises(BadField):
        fields.parse_target(raw)


def test_invite_link_message_says_what_to_paste():
    with pytest.raises(BadField, match="-100 id"):
        fields.parse_target("https://t.me/+AbCdEf123")


def test_numeric_id_added_later():
    assert fields.target_from_id("-1001940077808") == Target("-1001940077808", "1940077808")
    for bad in ("@name", "abc", "0", ""):
        with pytest.raises(BadField):
            fields.target_from_id(bad)


def test_bot_chat_and_recorder_id():
    assert fields.is_bot_chat("1385109737") and fields.is_bot_chat("@pocketsignalsbot")
    assert not fields.is_bot_chat("-1001940077808") and not fields.is_bot_chat("@magictrader")
    assert fields.recorder_id("-1001940077808") == -1001940077808
    assert fields.recorder_id("1385109737") == 1385109737
    assert fields.recorder_id("@name") == "@name"


@pytest.mark.parametrize("raw,norm", [
    ("UTC-4", "UTC-4"), ("utc-4", "UTC-4"), ("UTC+0", "UTC+0"), ("UTC", "UTC+0"), ("GMT", "UTC+0"),
    ("-03:00", "UTC-3"), ("+05:30", "UTC+5:30"), ("GMT+5:30", "UTC+5:30"), ("UTC-0", "UTC+0"), ("UTC+14", "UTC+14"),
    ("UTC-12", "UTC-12"), ("utc \u2212 3", "UTC-3"), ("America/New_York", "America/New_York"),
    ("america/sao_paulo", "America/Sao_Paulo"), ("Africa/Accra", "Africa/Accra"),
])
def test_timezone_normalised(raw, norm):
    assert fields.normalize_tz(raw) == norm


@pytest.mark.parametrize("raw", ["", "UTC+15", "UTC-13", "UTC+14:30", "UTC+5:10", "New York", "Mars/Olympus",
                                 "EST5EDTX", "../etc/passwd"])
def test_bad_timezones_refused(raw):
    with pytest.raises(BadField):
        fields.normalize_tz(raw)


def test_iana_zone_follows_daylight_saving_for_the_parser():
    winter, summer = datetime(2026, 1, 15, tzinfo=UTC), datetime(2026, 7, 15, tzinfo=UTC)
    assert fields.recorder_tz("America/New_York", winter) == "UTC-5"
    assert fields.recorder_tz("America/New_York", summer) == "UTC-4"
    assert fields.recorder_tz("Asia/Kolkata", summer) == "UTC+5:30"
    assert fields.recorder_tz("UTC-4", winter) == "UTC-4"


def test_templates_need_the_recorder_groups():
    magic = yaml.safe_load(open(RECORDER_CONFIG))["channels"][1]["templates"]
    assert fields.check_templates(magic) == magic
    for bad in (["(unclosed"], [r"^(?P<asset>\w+) (?P<time>\d+)$"],
                [r"(?P<asset>.)(?P<direction>.)(?P<time>.)(?P<x>.)"],
                ["x" * 401], ["(?P<asset>a)(?P<direction>b)(?P<time>c)"] * 6):
        with pytest.raises(BadField):
            fields.check_templates(bad)


def test_nudge_command():
    assert fields.check_command(" /start ") == "/start"
    for bad in ("start", "/", "/start now", "/" + "a" * 33):
        with pytest.raises(BadField):
            fields.check_command(bad)


def test_parser_defaults_mirror_recorder_config():
    assert parsing.PARSER_DEFAULTS == yaml.safe_load(open(RECORDER_CONFIG))["parser"]


def test_parser_cfg_matches_recorder_parser_cfg():
    """The dashboard builds the same parser settings the recorder builds for each live channel."""
    import sys
    sys.path.insert(0, os.path.join(REPO, "recorder"))
    try:
        from bs.store import channels as rec_channels
        from bs.store import parser_cfg as rec_parser_cfg
    finally:
        sys.path.remove(os.path.join(REPO, "recorder"))
    from app.channels.recorder_config import from_recorder
    cfg = yaml.safe_load(open(RECORDER_CONFIG))
    for entry, c in zip(cfg["channels"], rec_channels(cfg), strict=True):
        mine = parsing.parser_cfg(from_recorder(entry, cfg["parser"]["default_tz"]), datetime.now(UTC))
        assert mine == rec_parser_cfg(cfg, c["chat_id"]), c["label"]


def test_preview_magic_trader_real_card_with_template_and_levels():
    text, at = real("-1001940077808", 94834)
    magic = yaml.safe_load(open(RECORDER_CONFIG))["channels"][1]
    p = parsing.preview(text, at, ch(tz="UTC-3", format="custom", templates=magic["templates"], max_mg=2,
                                     unmarked_otc="weekend"))
    assert p["ok"] and p["kind"] == "signal" and p["why"] is None
    s = p["signals"][0]
    assert (s["asset"], s["direction"], s["expiry_s"], s["otc"]) == ("GBPCAD", "PUT", 300, True)
    assert s["entry"] == {"utc": "2026-11-28T04:30:00+00:00", "channel": "2026-11-28T01:30:00-03:00"}
    assert [m["channel"] for m in s["martingale"]] == ["2026-11-28T01:35:00-03:00", "2026-11-28T01:40:00-03:00"]
    assert "otc_assumed" in s["flags"]


def test_preview_lorenzo_real_card_utc():
    text, at = real("-1002074799242", 140381)
    s = parsing.preview(text, at, ch(tz="UTC+0"))["signals"][0]
    assert (s["asset"], s["direction"], s["entry"]["utc"]) == ("USDJPY", "CALL", "2026-11-28T06:05:00+00:00")
    assert len(s["martingale"]) == 3


def test_preview_evelyn_smart_real_card_late_flag():
    text, at = real("-1003180705668", 27702)
    s = parsing.preview(text, at, ch(tz="UTC-4"))["signals"][0]
    assert s["asset"] == "OMRCNY" and s["otc"] and len(s["martingale"]) == 3
    assert "posted_after_entry" in s["flags"]


def test_preview_result_and_chatter_say_why_not_a_signal():
    text, at = real("-1001940077808", 94845)
    p = parsing.preview(text, at, ch(tz="UTC-3"))
    assert not p["ok"] and p["kind"] == "result" and p["result"] == {"claim": "WIN", "step": 0, "asset": None}
    assert p["why"] == "A result post, not a signal."
    p = parsing.preview("Good morning traders, session soon", at, ch())
    assert not p["ok"] and p["why"]


def test_preview_po_signal_bot_card_and_chatter():
    at = datetime(2026, 11, 30, 9, 16, 12, tzinfo=UTC)
    p = parsing.preview(PO_CARD, at, ch(format="po_signal_bot", max_mg=0))
    s = p["signals"][0]
    assert p["ok"] and (s["asset"], s["direction"], s["otc"]) == ("YERUSD", "PUT", True)
    assert s["entry"]["utc"] == "2026-11-30T09:20:00+00:00" and s["martingale"] == []
    assert "entry_aligned_5min" in s["flags"]
    p = parsing.preview("Signal expired", at, ch(format="po_signal_bot"))
    assert not p["ok"] and "chatter" in p["why"]
    # the same card with the generic parser is not a signal: the format matters
    assert not parsing.preview(PO_CARD, at, ch())["ok"]


def test_preview_timezone_changes_entry():
    text, at = real("-1001940077808", 94834)
    tpl = yaml.safe_load(open(RECORDER_CONFIG))["channels"][1]["templates"]
    utc0 = parsing.preview(text, at, ch(tz="UTC+0", format="custom", templates=tpl))["signals"][0]["entry"]["utc"]
    utc3 = parsing.preview(text, at, ch(tz="UTC-3", format="custom", templates=tpl))["signals"][0]["entry"]["utc"]
    assert utc0 == "2026-11-28T01:30:00+00:00" and utc3 == "2026-11-28T04:30:00+00:00"


def test_preview_survives_a_template_the_parser_chokes_on():
    """An optional asset group that does not match makes the recorder's parser raise; the preview reports it."""
    p = parsing.preview("CALL 10:00", datetime(2026, 11, 25, 9, tzinfo=UTC),
                        ch(format="custom", templates=[r"^(?P<asset>EURUSD )?(?P<direction>CALL) (?P<time>\d+:\d+)"]))
    assert p["kind"] == "error" and not p["ok"] and "templates" in p["why"]
