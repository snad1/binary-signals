"""Recorder asset -> Pocket Option code, and read-only access to a temp copy of the recorder schema."""
import json
import sqlite3

import pytest
from po_demo import mapping
from po_demo.config import DEFAULT_CHANNELS, Settings, bare_id, normalize_channels
from po_demo.signals import SignalSource

LIVE = {"EURUSD_otc": {}, "EURUSD": {}, "USDPKR_otc": {}, "YERUSD_otc": {}, "Facebook_OTC": {}, "UKBrent_otc": {}, "#AAPL_otc": {}, "TON-USD_otc": {}}


@pytest.mark.parametrize("asset,source,want", [
    ("EURUSD", "otc", "EURUSD_otc"),
    ("EUR/USD", "otc", "EURUSD_otc"),
    ("EUR/USD OTC", "otc", "EURUSD_otc"),
    ("EURUSD", "mt5", "EURUSD"),
    ("USDPKR", "otc", "USDPKR_otc"),
    ("YERUSD", "otc", "YERUSD_otc"),
    ("USDPKR", "unsupported", None),     # no real-market USDPKR on PO
    ("GBPNZD", "otc", None),             # not in the live list
    ("GOLD", "otc", None),
    ("UKBRENT", "otc", "UKBrent_otc"),      # PocketSignals 2026-11-30, missed before (pairs only)
    ("UKBRENT_OTC", "otc", "UKBrent_otc"),
    ("#AAPL", "otc", "#AAPL_otc"),
    ("TON-USD", "otc", "TON-USD_otc"),      # PocketSignals 2026-11-30, missed (hyphen)
    ("TONUSD", "otc", "TON-USD_otc"),
    ("FACEBOOK", "otc", "Facebook_OTC"),
    ("", "otc", None),
    (None, "otc", None),
])
def test_map_signal(asset, source, want):
    assert mapping.map_signal(asset, source, LIVE) == want


def test_case_insensitive_live_code():
    assert mapping.map_signal("EURUSD", "otc", {"eurusd_OTC": {}}) == "eurusd_OTC"


def test_fallback_list_before_assets_arrive():
    assert mapping.map_signal("AUDCAD", "otc", {}) == "AUDCAD_otc"


RECORDER_SCHEMA = """
CREATE TABLE signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id INTEGER, chat_id TEXT, msg_id INTEGER, idx INTEGER,
  asset_raw TEXT, asset TEXT, source TEXT, symbol TEXT,
  direction TEXT, expiry_s INTEGER, entry_utc INTEGER, tz TEXT,
  mg_entries TEXT, flags TEXT, status TEXT, status_note TEXT,
  claimed TEXT, claimed_step INTEGER, claimed_msg_id INTEGER,
  verified TEXT, verified_step INTEGER, mismatch INTEGER,
  UNIQUE(chat_id, msg_id, idx));
CREATE TABLE channels (
  chat_id TEXT PRIMARY KEY, peer_id INTEGER, label TEXT, title TEXT, tz TEXT,
  expiry_s INTEGER, max_mg INTEGER, unmarked_otc TEXT, updated_utc INTEGER);
"""


@pytest.fixture
def recorder_db(tmp_path):
    p = tmp_path / "signals.db"
    con = sqlite3.connect(p)
    con.executescript(RECORDER_SCHEMA)
    rows = [
        ("3669697680", 1, "USD/BRL", "USDBRL", "otc", "CALL", 300, 1796027400, json.dumps([1796027700, 1796028000])),
        ("1940077808", 2, "NZD/USD", "NZDUSD", "mt5", "PUT", 300, 1796010600, "[]"),
        ("999", 3, "EUR/USD", "EURUSD", "otc", "PUT", 300, 1796010600, "[]"),
        ("1385109737", 4, "YER/USD", "YERUSD", "otc", "PUT", 300, 1796011200, "[]"),
        ("2074799242", 5, "EUR/GBP", "EURGBP", "otc", "CALL", 300, 1796018700, "not json"),
    ]
    for chat, msg, raw, asset, src, d, exp, entry, mge in rows:
        con.execute("INSERT INTO signals(chat_id,msg_id,idx,asset_raw,asset,source,direction,expiry_s,entry_utc,"
                    "mg_entries) VALUES (?,?,0,?,?,?,?,?,?,?)", (chat, msg, raw, asset, src, d, exp, entry, mge))
    con.execute("INSERT INTO channels(chat_id,label) VALUES ('1940077808','Magic Trader (recorder)')")
    con.commit()
    con.close()
    return p


def test_fetch_after_reads_all_and_marks_allowed(recorder_db):
    src = SignalSource(str(recorder_db))
    rows = src.fetch_after(0)
    assert [r.id for r in rows] == [1, 2, 3, 4, 5]
    assert [src.allowed(r) for r in rows] == [True, True, False, True, True]
    assert rows[0].mg_entries == [1796027700, 1796028000]
    assert rows[4].mg_entries == []
    assert rows[3].chat_id == "1385109737" and rows[3].source == "otc"
    assert [r.id for r in src.fetch_after(3)] == [4, 5]
    assert src.max_id() == 5


def test_recorder_db_is_opened_read_only(recorder_db):
    src = SignalSource(str(recorder_db))
    con = src._connect()
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("INSERT INTO channels(chat_id) VALUES ('x')")
    finally:
        con.close()


def test_labels_config_wins_and_unknown_chats_ignored(recorder_db):
    src = SignalSource(str(recorder_db))
    labels = src.labels()
    assert labels["1940077808"] == "Magic Trader"
    assert labels["1385109737"] == "PocketSignals"
    assert "999" not in labels


def test_channels_are_config_driven(tmp_path, monkeypatch):
    assert "1385109737" in DEFAULT_CHANNELS
    assert bare_id("-1003669697680") == "3669697680"
    assert bare_id("1385109737") == "1385109737"
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"channels": {"-1001940077808": "Magic", "1385109737": "PocketSignals"},
                               "exposure_cap": 120}))
    monkeypatch.setenv("PO_DEMO_ROOT", str(tmp_path))
    monkeypatch.delenv("PO_DEMO_CONFIG", raising=False)
    monkeypatch.delenv("PO_DEMO_EXPOSURE_CAP", raising=False)
    monkeypatch.delenv("PO_DEMO_SIGNALS_DB", raising=False)
    s = Settings.from_env()
    assert s.channels == {"1940077808": "Magic", "1385109737": "PocketSignals"}
    assert s.exposure_cap == 120
    assert normalize_channels([{"id": -1002074799242, "label": "Lorenzo"}]) == {"2074799242": "Lorenzo"}
    src = SignalSource(str(tmp_path / "x.db"), s.channels)
    assert src.chats == {"1940077808", "1385109737"}
