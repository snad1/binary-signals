"""Per-channel Reverse: a reversed channel's signal is traded in the opposite direction on every Martingale level,
the ladder records the signal direction, the traded direction and the flag, a switch change never touches a running
ladder, REAL accounts stay refused, old databases get the columns with reversed 0, and the tournament dry run
follows the demo ladder's TRADED direction. Fake Pocket Option server and fake dashboard only."""
import asyncio
import json
import os
import sqlite3

import pytest
import test_workers
from conftest import T0, FakeClock, FakePOServer, make_bot, make_signal, run
from test_dashboard_mode import _apply_after_first_order, payload
from test_workers import MAGIC, Rig, until

from po_demo import dashboard as dash
from po_demo import money_rules, tournament
from po_demo.config import Settings
from po_demo.store import Store

EVELYN = "3669697680"
POCKET = "1385109737"
mdash = test_workers.mdash            # fixtures shared with the worker tests
ssettings = test_workers.ssettings


def _dash_settings(settings, reversed_channels):
    return settings.with_dashboard(settings.channels, money_rules.to_po_config(
        {**money_rules.DEFAULTS, "expiry_mode": "fixed"}), reversed_channels=reversed_channels)


@pytest.mark.parametrize("signal_dir, traded", [("CALL", "put"), ("PUT", "call")])
def test_reversed_channel_trades_the_opposite_on_every_level(settings, guard, signal_dir, traded):
    settings.reversed_channels = frozenset({EVELYN})

    async def go():
        server = FakePOServer(results=["loss", "loss", "tie", "win"])
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        assert bot.handle_signal(make_signal(direction=signal_dir)) == "scheduled"
        await asyncio.gather(*list(bot.tasks))
        return bot, server
    bot, server = run(go())
    assert [o["action"] for o in server.orders] == [traded] * 4
    assert all(o["isDemo"] == 1 for o in server.orders)
    sig = bot.s.signal(1)
    lad = bot.s.ladder(sig["ladder_id"])
    assert (lad["direction"], lad["signal_direction"], lad["reversed"]) == (traded.upper(), signal_dir, 1)
    assert lad["status"] == "won" and lad["final_level"] == 2
    assert (sig["direction"], sig["traded_direction"], sig["reversed"]) == (signal_dir, traded.upper(), 1)
    # the result is judged on the traded direction: the fake server's "win" means the PUT/CALL actually sent won
    assert [o["result"] for o in bot.s.orders(lad["id"])] == ["loss", "loss", "tie", "win"]


def test_other_channels_keep_the_signal_direction(settings, guard):
    settings.reversed_channels = frozenset({POCKET})

    async def go():
        server = FakePOServer(results=["win"])
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        bot.handle_signal(make_signal(chat=EVELYN, direction="CALL"))
        await asyncio.gather(*list(bot.tasks))
        return bot, server
    bot, server = run(go())
    lad = bot.s.ladder(bot.s.signal(1)["ladder_id"])
    assert server.orders[0]["action"] == "call"
    assert (lad["direction"], lad["signal_direction"], lad["reversed"]) == ("CALL", "CALL", 0)
    assert bot.s.signal(1)["traded_direction"] == "CALL" and bot.s.signal(1)["reversed"] == 0


@pytest.mark.parametrize("start_on", [True, False])
def test_switching_mid_ladder_keeps_the_running_ladder_direction(settings, guard, start_on):
    """Turned off (or on) after the first order: every level of that ladder keeps its direction; the next ladder
    follows the new switch."""
    async def go():
        server = FakePOServer(results=["loss"] * 3 + ["win"] + ["win"])
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        bot.apply_remote(_dash_settings(settings, {EVELYN} if start_on else set()), dash.Controls(), "aaaa00000001")
        flipped = _dash_settings(settings, set() if start_on else {EVELYN})
        _apply_after_first_order(server, lambda: bot.apply_remote(flipped, dash.Controls(), "bbbb00000002"))
        bot.handle_signal(make_signal(direction="CALL"))
        await asyncio.gather(*list(bot.tasks))
        bot.handle_signal(make_signal(sid=2, direction="CALL", entry=int(bot.clock.now()) + 120))
        await asyncio.gather(*list(bot.tasks))
        return bot, server
    bot, server = run(go())
    first, second = ("put", "call") if start_on else ("call", "put")
    assert [o["action"] for o in server.orders] == [first] * 4 + [second]
    assert bot.s.ladder(bot.s.signal(1)["ladder_id"])["reversed"] == int(start_on)
    assert bot.s.ladder(bot.s.signal(2)["ladder_id"])["reversed"] == int(not start_on)


def test_same_trade_check_uses_the_traded_direction(settings, guard):
    """A reversed PUT is a CALL trade: it joins a running CALL ladder on the same asset, and a reversed CALL (a PUT
    trade) opens its own ladder."""
    settings.reversed_channels = frozenset({EVELYN})

    async def go():
        bot = await make_bot(settings, FakePOServer(), guard, clock=FakeClock(T0 + 60))
        a = bot.handle_signal(make_signal(1, chat=POCKET, direction="CALL", entry=int(T0 + 300),
                                          flags=["entry_aligned_5min"]))
        b = bot.handle_signal(make_signal(2, chat=EVELYN, direction="PUT", entry=int(T0 + 900)))
        c = bot.handle_signal(make_signal(3, chat=EVELYN, direction="CALL", entry=int(T0 + 900)))
        for t in list(bot.tasks):
            t.cancel()
        return bot, (a, b, c)
    bot, st = run(go())
    assert st == ("scheduled", "shared", "scheduled")
    assert bot.s.signal(1)["ladder_id"] == bot.s.signal(2)["ladder_id"]
    assert bot.s.signal(2)["reversed"] == 1 and bot.s.signal(2)["traded_direction"] == "CALL"
    lad3 = bot.s.ladder(bot.s.signal(3)["ladder_id"])
    assert (lad3["direction"], lad3["signal_direction"]) == ("PUT", "CALL")


# ---------- dashboard payload and config.json ----------

def test_payload_reversed_channels_are_optional_and_checked():
    assert dash.parse_config(payload(), 7).reversed_channels == frozenset()
    rc = dash.parse_config({**payload(), "reversed_channels": ["1940077808"]}, 7)
    assert rc.reversed_channels == frozenset({"1940077808"})
    for bad in (["3669697680"], "1940077808", [1940077808], {"1940077808": True}):
        with pytest.raises(dash.InvalidConfig):
            dash.parse_config({**payload(), "reversed_channels": bad}, 7)


def test_real_account_is_still_refused_with_reverse_on():
    with pytest.raises(dash.RealAccountRefused):
        dash.parse_config({**payload(kind="real"), "reversed_channels": ["1940077808"]}, 7)


def test_sync_settings_carry_the_reversed_channels(settings):
    sync = dash.Sync(settings, None, os.path.join(settings.data_dir, "c.json"))
    sync.current = dash.parse_config({**payload(), "reversed_channels": ["1940077808"]}, 7)
    s = sync.settings()
    assert s.reversed_channels == frozenset({"1940077808"}) and settings.reversed_channels == frozenset()


def test_file_mode_config_json_reversed_channels(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"channels": {"-1001940077808": "Magic Trader"},
                               "reversed_channels": ["-1001940077808"]}))
    monkeypatch.setenv("PO_DEMO_CONFIG", str(cfg))
    monkeypatch.setenv("PO_DEMO_ROOT", str(tmp_path))
    assert Settings.from_env().reversed_channels == frozenset({"1940077808"})
    cfg.write_text(json.dumps({"channels": {"-1001940077808": "Magic Trader"}}))
    assert Settings.from_env().reversed_channels == frozenset()


# ---------- SQLite migration ----------

OLD_SCHEMA = """
CREATE TABLE signals_seen(signal_id INTEGER PRIMARY KEY, chat_id TEXT, channel TEXT, asset_raw TEXT, asset TEXT,
  source TEXT, po_asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, mg_entries TEXT,
  status TEXT, ladder_id INTEGER, seen_utc REAL, note TEXT, account_id INTEGER NOT NULL DEFAULT 1);
CREATE TABLE ladders(id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER UNIQUE, chat_id TEXT, channel TEXT,
  asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, seen_utc REAL, status TEXT,
  final_level INTEGER, pnl REAL DEFAULT 0, payout_pct REAL, created_utc REAL, started_utc REAL, ended_utc REAL,
  note TEXT, account_id INTEGER NOT NULL DEFAULT 1, expiry_s INTEGER, expiry_source TEXT);
CREATE TABLE orders(id INTEGER PRIMARY KEY AUTOINCREMENT, ladder_id INTEGER NOT NULL, level INTEGER NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0, stake REAL, payout_pct REAL, request_id TEXT UNIQUE, deal_id TEXT, status TEXT,
  open_utc REAL, expected_close_utc REAL, close_utc REAL, result TEXT, pnl REAL, raw_profit REAL,
  balance_before REAL, note TEXT, account_id INTEGER NOT NULL DEFAULT 1, UNIQUE(ladder_id, level, attempt));
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
INSERT INTO meta VALUES('account_id', '1');
INSERT INTO ladders(signal_id, asset, direction, status, pnl) VALUES(5, 'EURUSD_otc', 'PUT', 'won', 0.85);
INSERT INTO signals_seen(signal_id, direction, status, ladder_id) VALUES(5, 'PUT', 'scheduled', 1);
"""


def test_old_database_gets_the_reverse_columns_with_reversed_0(tmp_path):
    path = str(tmp_path / "po_demo.db")
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    con.close()
    s = Store(path)
    lad, sig = s.ladder(1), s.signal(5)
    assert (lad["direction"], lad["signal_direction"], lad["reversed"], lad["pnl"]) == ("PUT", None, 0, 0.85)
    assert (sig["traded_direction"], sig["reversed"]) == (None, 0)
    s.db.close()
    s = Store(path)   # opening again changes nothing
    assert s.ladder(1)["reversed"] == 0
    assert [r[1] for r in s.db.execute("PRAGMA table_info(ladders)")].count("reversed") == 1


# ---------- tournament dry run ----------

def test_dry_copy_takes_the_reverse_fields_of_the_demo_ladder(tmp_path):
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.executescript(OLD_SCHEMA)
    con.close()
    ro = tournament._ro(str(old))
    row = ro.execute("SELECT * FROM ladders").fetchone()
    assert tournament._reverse_of(row) == {"signal_direction": None, "reversed": 0}
    ro.close()
    new = Store(str(tmp_path / "new.db"), 7)
    new.new_ladder(signal_id=1, asset="EURUSD_otc", direction="PUT", signal_direction="CALL", reversed=1)
    new.db.close()
    ro = tournament._ro(str(tmp_path / "new.db"))
    assert tournament._reverse_of(ro.execute("SELECT * FROM ladders").fetchone()) == {
        "signal_direction": "CALL", "reversed": 1}
    ro.close()


def test_dry_run_follows_the_demo_ladders_traded_direction(ssettings, mdash):
    ssettings.tournament_enabled = True
    ssettings.tournament_shadow_account_id = 7
    mdash.add(7, "demo-session-7")
    mdash.set(7, reversed=True)
    mdash.add(9, None, kind="tournament")
    rig = Rig(ssettings, results={7: ["loss", "win"]})

    def q(aid, sql):
        return rig.q(aid, sql)

    async def go():
        t = asyncio.create_task(rig.sup.run())
        try:
            await until(lambda: rig.watermarked(7))
            await until(lambda: os.path.exists(rig.db(9)) and bool(q(9, "SELECT v FROM meta WHERE k='shadow_rowid'")))
            rig.signal(201, direction="CALL")
            await until(lambda: any(r[0] == "won" for r in q(9, "SELECT status FROM ladders")), timeout=15)
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
    run(go())
    assert [o["action"] for o in rig.servers[7].orders] == ["put", "put"]
    want = [("PUT", "CALL", 1, "won")]
    assert q(7, "SELECT direction, signal_direction, reversed, status FROM ladders") == want
    assert q(9, "SELECT direction, signal_direction, reversed, status FROM ladders") == want
    assert q(9, "SELECT direction, traded_direction, reversed FROM signals_seen") == [("CALL", "PUT", 1)]
    assert set(rig.servers) == {7}   # the dry run never opened a socket
    assert MAGIC in rig.sources[7].chats
