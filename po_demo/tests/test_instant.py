"""Per-channel Instant entry: the first order goes in when the bot sees the signal instead of at its entry time, with
the signal's own expiry from that moment; later Martingale levels, Reverse, the same-trade check, the entry checks and
the 22:00 rollover retry work as before. Off (the default) changes nothing. Fake Pocket Option server, fake dashboard
and fake clock only."""
import asyncio
import json
import os
import sqlite3

import pytest
import test_workers
from conftest import T0, FakeClock, FakePOServer, make_bot, make_signal, run
from test_dashboard_mode import payload
from test_workers import MAGIC, Rig, until

from po_demo import dashboard as dash
from po_demo import tournament
from po_demo.config import Settings
from po_demo.store import Store

EVELYN = "3669697680"
POCKET = "1385109737"
mdash = test_workers.mdash
ssettings = test_workers.ssettings


async def _one(settings, guard, sig, server=None, clock=None):
    server = server or FakePOServer(results=["win"])
    bot = await make_bot(settings, server, guard, clock=clock or FakeClock(T0 + 60))
    status = bot.handle_signal(sig)
    await asyncio.gather(*list(bot.tasks))
    sl = bot.s.signal(sig.id)
    lad = bot.s.ladder(sl["ladder_id"]) if sl["ladder_id"] else None
    orders = bot.s.orders(lad["id"]) if lad else []
    return bot, server, status, sl, lad, orders


@pytest.mark.parametrize("chat, flags", [(EVELYN, []), (POCKET, ["entry_aligned_5min"])])
def test_instant_places_when_seen_not_at_the_entry_time(settings, guard, chat, flags):
    """Stated time (Evelyn) and timeless (PocketSignals): seen at T0+60, entry at T0+300 -> order at T0+60."""
    settings.instant_channels = frozenset({chat})
    _, server, status, sl, lad, orders = run(_one(settings, guard, make_signal(chat=chat, flags=flags)))
    assert status == "scheduled" and len(server.orders) == 1
    assert orders[0]["open_utc"] == T0 + 60
    assert server.orders[0]["time"] == 300   # expiry counted from the actual placement
    assert orders[0]["expected_close_utc"] == T0 + 60 + 300
    assert (lad["instant"], lad["aligned_entry_utc"], lad["scheduled_entry_utc"]) == (1, T0 + 60, T0 + 300)
    assert (lad["placed_utc"], lad["seen_to_place_s"], lad["schedule_to_place_s"]) == (T0 + 60, 0.0, -240.0)
    assert sl["instant"] == 1 and lad["status"] == "won"


def test_off_keeps_the_scheduled_entry(settings, guard):
    settings.instant_channels = frozenset({POCKET})   # another channel only
    _, _, status, sl, lad, orders = run(_one(settings, guard, make_signal(chat=EVELYN)))
    assert status == "scheduled" and orders[0]["open_utc"] == T0 + 300
    assert (lad["instant"], lad["aligned_entry_utc"], lad["scheduled_entry_utc"]) == (0, T0 + 300, T0 + 300)
    assert (lad["seen_to_place_s"], lad["schedule_to_place_s"]) == (240.0, 0.0)
    assert sl["instant"] == 0 and sl["note"] is None


def test_late_call_is_skipped_off_and_traded_at_once_on(settings, guard):
    """Seen 60 s after its stated entry time: off = late (the existing rule); on = traded now, lateness recorded."""
    sig = make_signal(entry=int(T0))
    _, server, status, _, lad, _ = run(_one(settings, guard, sig))
    assert status == "late" and lad is None and server.orders == []

    settings.instant_channels = frozenset({EVELYN})
    settings.root = settings.root + "/on"
    os.makedirs(settings.data_dir, exist_ok=True)
    _, server, status, sl, lad, orders = run(_one(settings, guard, sig))
    assert status == "scheduled" and orders[0]["open_utc"] == T0 + 60
    assert (lad["instant"], lad["scheduled_entry_utc"], lad["schedule_to_place_s"]) == (1, T0, 60.0)
    assert sl["note"] == "instant entry 60 s after its entry time"


def test_a_whole_expiry_late_keeps_the_existing_rule(settings, guard):
    """Seen 300 s or more after its entry time the trade it describes is over: a stated-time call stays late and a
    timeless one goes to the next mark, as with the switch off."""
    settings.instant_channels = frozenset({EVELYN, POCKET})
    _, server, status, sl, lad, _ = run(_one(settings, guard, make_signal(entry=int(T0) - 240)))
    assert status == "late" and server.orders == [] and sl["instant"] == 0
    assert sl["note"] == "instant entry skipped: seen 300 s after its entry time"

    settings.root = settings.root + "/b"
    os.makedirs(settings.data_dir, exist_ok=True)
    sig = make_signal(chat=POCKET, entry=int(T0) - 300, flags=["entry_aligned_5min"])
    _, _, status, sl, lad, orders = run(_one(settings, guard, sig))
    assert status == "scheduled" and lad["instant"] == 0 and orders[0]["open_utc"] == T0 + 300


def test_martingale_after_an_instant_entry_follows_each_result(settings, guard):
    settings.instant_channels = frozenset({EVELYN})
    server = FakePOServer(results=["loss", "loss", "win"])
    _, server, _, _, lad, orders = run(_one(settings, guard, make_signal(), server=server))
    opens = [o["open_utc"] for o in orders]
    assert opens == [T0 + 60, T0 + 60 + 301, T0 + 60 + 602]   # each level right after the previous result
    assert [o["level"] for o in orders] == [0, 1, 2] and lad["status"] == "won" and lad["final_level"] == 2
    assert [o["action"] for o in server.orders] == ["call"] * 3


def test_reverse_and_instant_together(settings, guard):
    settings.instant_channels = settings.reversed_channels = frozenset({EVELYN})
    server = FakePOServer(results=["loss", "win"])
    _, server, _, _, lad, orders = run(_one(settings, guard, make_signal(direction="CALL"), server=server))
    assert [o["action"] for o in server.orders] == ["put", "put"]
    assert orders[0]["open_utc"] == T0 + 60
    assert (lad["direction"], lad["signal_direction"], lad["reversed"], lad["instant"]) == ("PUT", "CALL", 1, 1)


def test_entry_checks_still_apply_to_an_instant_entry(settings, guard):
    settings.instant_channels = frozenset({EVELYN})
    _, server, _, _, lad, _ = run(_one(settings, guard, make_signal(), server=FakePOServer(payout=70)))
    assert lad["status"] == "low_payout" and server.orders == []


def test_same_trade_joins_the_running_instant_ladder(settings, guard):
    """A second channel's call on the same asset and direction joins the instant ladder (one trade, credited to
    both); the opposite direction opens its own."""
    settings.instant_channels = frozenset({EVELYN, POCKET})

    async def go():
        bot = await make_bot(settings, FakePOServer(auto_close=False), guard, clock=FakeClock(T0 + 60))
        a = bot.handle_signal(make_signal(1, chat=EVELYN, direction="CALL"))
        await asyncio.sleep(0.05)
        b = bot.handle_signal(make_signal(2, chat=POCKET, direction="CALL", flags=["entry_aligned_5min"]))
        c = bot.handle_signal(make_signal(3, chat=POCKET, direction="PUT", flags=["entry_aligned_5min"]))
        for t in list(bot.tasks):
            t.cancel()
        await asyncio.gather(*list(bot.tasks), return_exceptions=True)
        return bot, (a, b, c)
    bot, st = run(go())
    assert st == ("scheduled", "shared", "scheduled")
    assert bot.s.signal(1)["ladder_id"] == bot.s.signal(2)["ladder_id"] != bot.s.signal(3)["ladder_id"]


def test_rollover_refusal_is_still_retried_for_an_instant_entry(settings, guard):
    settings.instant_channels = frozenset({EVELYN})
    server = FakePOServer(results=["win"], reject=["IncorrectExpTime"] * 3)
    _, server, _, _, lad, orders = run(_one(settings, guard, make_signal(), server=server))
    assert server.rejected == 3 and len(orders) == 1 and lad["status"] == "won"
    assert orders[0]["open_utc"] == T0 + 60 + 3 * settings.exptime_retry_s


def test_restart_before_the_instant_order_is_a_missed_restart(settings, guard):
    """An instant ladder whose order never went out before a restart is not placed late on the next start."""
    async def go():
        server = FakePOServer()
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        bot.s.new_ladder(signal_id=9, asset="EURUSD_otc", direction="CALL", aligned_entry_utc=T0 + 60,
                         seen_utc=T0 + 60, status="scheduled", expiry_s=300, instant=1, scheduled_entry_utc=T0 + 300)
        bot.clock.t = T0 + 70
        await bot.reconcile()
        return bot, server
    bot, server = run(go())
    assert bot.s.ladder(1)["status"] == "missed_restart" and server.orders == []


# ---------- config: dashboard payload, config.json, supervisor worker ----------

def test_payload_instant_channels_are_optional_and_checked():
    assert dash.parse_config(payload(), 7).instant_channels == frozenset()
    rc = dash.parse_config({**payload(), "instant_channels": ["1940077808"]}, 7)
    assert rc.instant_channels == frozenset({"1940077808"}) and rc.reversed_channels == frozenset()
    for bad in (["3669697680"], "1940077808", [1940077808], {"1940077808": True}):
        with pytest.raises(dash.InvalidConfig, match="instant channels"):
            dash.parse_config({**payload(), "instant_channels": bad}, 7)


def test_real_payload_carries_instant_channels():
    body = {**payload(kind="real"), "real": {"enabled": True, "opt_in_id": 3}, "instant_channels": ["1940077808"]}
    assert dash.parse_real_config(body, 7).instant_channels == frozenset({"1940077808"})
    with pytest.raises(dash.RealAccountRefused):
        dash.parse_config(body, 7)


def test_sync_settings_carry_the_instant_channels(settings):
    sync = dash.Sync(settings, None, os.path.join(settings.data_dir, "c.json"))
    sync.current = dash.parse_config({**payload(), "instant_channels": ["1940077808"]}, 7)
    s = sync.settings()
    assert s.instant_channels == frozenset({"1940077808"}) and settings.instant_channels == frozenset()


def test_file_mode_config_json_instant_channels(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"channels": {"1385109737": "PocketSignals"}, "instant_channels": ["1385109737"]}))
    monkeypatch.setenv("PO_DEMO_CONFIG", str(cfg))
    monkeypatch.setenv("PO_DEMO_ROOT", str(tmp_path))
    assert Settings.from_env().instant_channels == frozenset({POCKET})
    cfg.write_text(json.dumps({"channels": {"1385109737": "PocketSignals"}}))
    assert Settings.from_env().instant_channels == frozenset()


def test_supervisor_worker_takes_the_dashboard_switch(ssettings, mdash):
    mdash.add(7, "demo-session-7")
    mdash.set(7, instant=True)
    rig = Rig(ssettings, results={7: ["win"]})

    async def go():
        t = asyncio.create_task(rig.sup.run())
        try:
            await until(lambda: rig.watermarked(7))
            rig.rows.append(make_signal(sid=201, chat=MAGIC, entry=int(T0 + 300), flags=["entry_aligned_5min"]))
            await until(lambda: any(r[0] == "won" for r in rig.q(7, "SELECT status FROM ladders")), timeout=15)
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
    run(go())
    (inst, seen, placed, sched), = rig.q(7, "SELECT instant, seen_utc, placed_utc, scheduled_entry_utc FROM ladders")
    assert inst == 1 and placed == seen and sched == T0 + 300
    assert rig.q(7, "SELECT open_utc FROM orders") == [(seen,)]


# ---------- SQLite migration and the tournament dry run ----------

OLD_SCHEMA = """
CREATE TABLE signals_seen(signal_id INTEGER PRIMARY KEY, chat_id TEXT, channel TEXT, asset_raw TEXT, asset TEXT,
  source TEXT, po_asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, mg_entries TEXT,
  status TEXT, ladder_id INTEGER, seen_utc REAL, note TEXT, account_id INTEGER NOT NULL DEFAULT 1,
  traded_direction TEXT, reversed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE ladders(id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER UNIQUE, chat_id TEXT, channel TEXT,
  asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, seen_utc REAL, status TEXT,
  final_level INTEGER, pnl REAL DEFAULT 0, payout_pct REAL, created_utc REAL, started_utc REAL, ended_utc REAL,
  note TEXT, account_id INTEGER NOT NULL DEFAULT 1, expiry_s INTEGER, expiry_source TEXT, signal_direction TEXT,
  reversed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE orders(id INTEGER PRIMARY KEY AUTOINCREMENT, ladder_id INTEGER NOT NULL, level INTEGER NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0, stake REAL, payout_pct REAL, request_id TEXT UNIQUE, deal_id TEXT, status TEXT,
  open_utc REAL, expected_close_utc REAL, close_utc REAL, result TEXT, pnl REAL, raw_profit REAL,
  balance_before REAL, note TEXT, account_id INTEGER NOT NULL DEFAULT 1, UNIQUE(ladder_id, level, attempt));
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
INSERT INTO meta VALUES('account_id', '1');
INSERT INTO ladders(signal_id, asset, direction, status, pnl) VALUES(5, 'EURUSD_otc', 'PUT', 'won', 0.85);
INSERT INTO signals_seen(signal_id, direction, status, ladder_id) VALUES(5, 'PUT', 'scheduled', 1);
"""


def test_old_database_gets_the_instant_columns_with_instant_0(tmp_path):
    path = str(tmp_path / "po_demo.db")
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    con.close()
    s = Store(path)
    lad = s.ladder(1)
    assert (lad["instant"], lad["scheduled_entry_utc"], lad["placed_utc"], lad["pnl"]) == (0, None, None, 0.85)
    assert s.signal(5)["instant"] == 0
    s.db.close()
    s = Store(path)
    assert [r[1] for r in s.db.execute("PRAGMA table_info(ladders)")].count("instant") == 1


def test_dry_copy_takes_the_instant_fields(tmp_path):
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.executescript(OLD_SCHEMA)
    con.close()
    ro = tournament._ro(str(old))
    assert tournament._instant_of(ro.execute("SELECT * FROM ladders").fetchone()) == {
        "instant": 0, "scheduled_entry_utc": None}
    ro.close()
    new = Store(str(tmp_path / "new.db"), 7)
    new.new_ladder(signal_id=1, asset="EURUSD_otc", direction="PUT", instant=1, scheduled_entry_utc=T0 + 300)
    new.db.close()
    ro = tournament._ro(str(tmp_path / "new.db"))
    assert tournament._instant_of(ro.execute("SELECT * FROM ladders").fetchone()) == {
        "instant": 1, "scheduled_entry_utc": T0 + 300}
    ro.close()
