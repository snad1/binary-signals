"""Real-money mode (po_demo/real.py, docs/REAL_TRADING.md) against fakes only: no network, no real Pocket Option.

Covers: off by default and fail closed (host switch, opt-in, stale or missing config), real trades with the
account's configured settings (Martingale depth, base stake, Reverse), demo/real mismatch HALTs, the send-side guard,
switch-off mid-ladder, the optional daily loss stop of the Money page, and the result events for the alerts."""
import asyncio
import dataclasses
import json
import os
import time

import pytest
from conftest import REAL_AUTH, FakeClock, FakePOServer, FakeSource, make_signal, run
from test_dashboard_mode import payload

from po_demo import dashboard as dash
from po_demo import real, supervisor
from po_demo.config import DEMO_URLS, Settings
from po_demo.guard import GuardError
from po_demo.store import Store

ACC = 9
CHAT = "3669697680"


def rpayload(enabled=True, opt_in_id=1, channels=None, values=None, reversed_channels=None):
    p = payload(kind="real", account_id=ACC, channels={CHAT: "Evelyn", "1940077808": "Magic"} if channels is None
                else channels, values=values)
    p["real"] = {"enabled": enabled, "opt_in_id": opt_in_id}
    if reversed_channels:
        p["reversed_channels"] = reversed_channels
    return p


class FakeRealServer(FakePOServer):
    """The demo fake with every message on the REAL balance (isDemo 0), as a real account would answer."""

    def __init__(self, **kw):
        kw.setdefault("balance", 1000.0)
        super().__init__(balance_is_demo=0, deal_is_demo=0, **kw)

    async def on_client(self, ws, m):
        if not m.startswith('42["openOrder"'):
            return await super().on_client(ws, m)
        d = json.loads(m[2:])[1]
        self.orders.append(d)
        self.n += 1
        did = f"R{self.n}"
        ws.push_event("successopenOrder", {"id": did, "requestId": d["requestId"], "asset": d["asset"],
                                           "amount": d["amount"], "isDemo": 0, "percentProfit": self.payout})
        if self.auto_close:
            self.clock.t += float(d.get("time", 300)) + 1.0
            self.close_deal(ws, did, d["action"], d["amount"], self.results.pop(0) if self.results else "loss")


class Outbox:
    def __init__(self, fail=False):
        self.events, self.fail = [], fail

    def post_real_event(self, body):
        if self.fail:
            raise dash.DashboardError("down")
        self.events.append(body)


@pytest.fixture
def rsettings(tmp_path):
    s = Settings(root=str(tmp_path), signals_db=str(tmp_path / "signals.db"))
    s.apply({"settings_source": "dashboard", "bot_mode": "supervisor", "real_trading_enabled": True})
    s.dashboard_account_id = ACC
    s.data_root = str(tmp_path / "data" / "accounts" / str(ACC))
    os.makedirs(s.data_dir, exist_ok=True)
    return s


def make_sync(settings, p, client=None):
    sync = dash.Sync(settings, client or Outbox(), settings.dashboard_cache_path, parser=dash.parse_real_config)
    sync.current = dash.parse_real_config(p, ACC)
    sync.source, sync.last_ok = "dashboard", time.monotonic()
    return sync


async def real_bot(settings, server, p=None, client=None):
    guard = real.RealGuard(settings.halt_path)
    c = real.RealClient(REAL_AUTH, guard, real.REAL_URLS, connect=server.connect, ready_timeout=2.0)
    await c.connect_once()
    clock = FakeClock()
    server.clock = clock
    sync = make_sync(settings, p or rpayload(), client)
    bot = real.RealBot(sync.settings(), c, Store(settings.db_path, ACC), FakeSource(), clock, sync=sync)
    bot.apply_sync()
    return bot


async def ladder(bot, sid, direction="CALL", chat=CHAT):
    status = bot.handle_signal(make_signal(sid=sid, chat=chat, direction=direction,
                                           entry=int(bot.clock.now()) + 60))
    await asyncio.gather(*list(bot.tasks))
    return status


def ladders(bot):
    return [tuple(r) for r in bot.s.db.execute("SELECT status, final_level, pnl FROM ladders ORDER BY id")]


def events(bot):
    return [json.loads(r["body"]) for r in bot.s.db.execute("SELECT body FROM real_events ORDER BY id")]


# ---------- off by default, fail closed ----------

def test_real_trading_is_off_by_default_and_only_json_true_turns_it_on():
    assert Settings().real_trading_enabled is False
    for v in ("true", 1, "1", None, False):
        assert Settings().apply({"real_trading_enabled": v}).real_trading_enabled is False
    assert Settings().apply({"real_trading_enabled": True}).real_trading_enabled is True


def test_supervisor_runs_a_real_account_only_with_switch_opt_in_and_session(rsettings):
    row = {"id": ACC, "kind": "real", "enabled": True, "has_session": True, "session_fingerprint": "f" * 64,
           "real_trading": True}
    off = dataclasses.replace(rsettings, real_trading_enabled=False)
    assert "real trading is off on this host" in supervisor.Supervisor(off, None).plan([row])[ACC][1]
    sup = supervisor.Supervisor(rsettings, None)
    assert sup.plan([row])[ACC] == ("f" * 64, None)
    assert "not opted in" in sup.plan([{**row, "real_trading": False}])[ACC][1]
    assert "not opted in" in sup.plan([{k: v for k, v in row.items() if k != "real_trading"}])[ACC][1]
    assert "switched off" in sup.plan([{**row, "enabled": False}])[ACC][1]
    assert "no session" in sup.plan([{**row, "has_session": False}])[ACC][1]
    assert "legacy" in sup.plan([{**row, "id": 1}])[1][1]


def test_real_worker_refuses_when_the_host_switch_is_off_or_for_the_legacy_account(rsettings):
    off = dataclasses.replace(rsettings, real_trading_enabled=False)
    with pytest.raises(real.RealOff):
        run(real.amain_real(off, rsettings, "tok", "f" * 64))
    legacy = dataclasses.replace(rsettings, dashboard_account_id=rsettings.legacy_account_id)
    with pytest.raises(real.RealGuardError):
        run(real.amain_real(rsettings, legacy, "tok", "f" * 64))


def test_parsers_keep_real_and_demo_apart_and_need_the_opt_in_block():
    with pytest.raises(dash.RealAccountRefused):
        dash.parse_config(rpayload(), ACC)
    with pytest.raises(dash.InvalidConfig):
        dash.parse_real_config(payload(account_id=ACC), ACC)
    for bad in (None, {}, {"enabled": "yes", "opt_in_id": 1}, {"enabled": True}, {"enabled": True, "opt_in_id": -1},
                {"enabled": True, "opt_in_id": True}):
        p = rpayload()
        p["real"] = bad
        with pytest.raises(dash.InvalidConfig):
            dash.parse_real_config(p, ACC)
    rc = dash.parse_real_config(rpayload(reversed_channels=[CHAT]), ACC)
    assert rc.real == {"enabled": True, "opt_in_id": 1} and rc.reversed_channels == {CHAT} and len(rc.channels) == 2


# ---------- real vs demo verification ----------

def test_real_client_refuses_demo_frames_and_demo_hosts(rsettings):
    g = real.RealGuard(rsettings.halt_path)
    with pytest.raises(real.RealGuardError):
        real.RealClient(REAL_AUTH.replace('"isDemo":0', '"isDemo":1'), g, real.REAL_URLS)
    with pytest.raises(real.RealGuardError):
        real.RealClient(REAL_AUTH.replace(',"isDemo":0', ""), g, real.REAL_URLS)
    with pytest.raises(real.RealGuardError):
        real.RealClient(REAL_AUTH, g, DEMO_URLS)


def test_demo_balance_on_a_real_account_halts(rsettings):
    server = FakePOServer(balance_is_demo=1)

    async def go():
        c = real.RealClient(REAL_AUTH, real.RealGuard(rsettings.halt_path), real.REAL_URLS, connect=server.connect,
                            ready_timeout=2.0)
        with pytest.raises(GuardError):
            await c.connect_once()

    run(go())
    assert "says DEMO" in open(rsettings.halt_path).read() and not server.orders


def test_balance_without_isdemo_0_leaves_the_account_unverified(rsettings):
    server = FakeRealServer()
    server.balance_is_demo = "missing"

    async def go():
        c = real.RealClient(REAL_AUTH, real.RealGuard(rsettings.halt_path), real.REAL_URLS, connect=server.connect,
                            ready_timeout=0.3)
        with pytest.raises(ConnectionError):
            await c.connect_once()
        assert c.demo_ok is False and c.balance is None

    run(go())
    assert not os.path.exists(rsettings.halt_path)


def test_send_guard_refuses_demo_orders_unauthorised_stakes_and_other_events(rsettings):
    def frame(**d):
        return "42" + json.dumps(["openOrder", {"asset": "X", "amount": 1.0, "isDemo": 0, **d}])

    g = real.RealGuard(rsettings.halt_path)
    g.check_outgoing("40")
    g.check_outgoing('42["ps"]')
    no_flag = '42["openOrder",{"asset":"X","amount":1.0}]'
    for bad in (frame(isDemo=1), no_flag, frame(isDemo=False), '42["switchBalance",{}]', frame(amount=25.0)):
        g.max_stake = 10.0
        with pytest.raises(real.RealGuardError):
            g.check_outgoing(bad)
    g.max_stake = 1.0
    g.check_outgoing(frame())
    with pytest.raises(real.RealGuardError):   # the authorisation is used up by one order
        g.check_outgoing(frame())


def test_generic_demo_order_path_halts_on_a_real_client(rsettings):
    async def go():
        bot = await real_bot(rsettings, FakeRealServer())
        with pytest.raises(real.RealGuardError):
            await bot.c.place_order("EURUSD_otc", 1.0, "call", "r", 300, 5)

    run(go())


# ---------- trading with the configured settings ----------

def test_real_trades_the_configured_martingale_depth_and_base_stake(rsettings):
    server = FakeRealServer(results=["loss"] * 10)

    async def go():
        bot = await real_bot(rsettings, server, rpayload(values={"max_level": 5, "base_stake": 2.0}))
        assert (bot.cfg.max_level, bot.cfg.base_stake) == (5, 2.0)
        await ladder(bot, 1)
        return bot

    bot = run(go())
    assert len(server.orders) == 6 and server.orders[0]["amount"] == 2.0
    assert all(o["isDemo"] == 0 for o in server.orders)
    assert ladders(bot)[0][:2] == ("full_loss", 5)


def test_default_settings_run_the_demo_depth_on_any_channel_with_reverse(rsettings):
    server = FakeRealServer(results=["loss"] * 7 + ["win"])

    async def go():
        bot = await real_bot(rsettings, server, rpayload(reversed_channels=["1940077808"]))
        await ladder(bot, 1, chat="1940077808")
        return bot

    bot = run(go())
    assert len(server.orders) == 8 and all(o["action"] == "put" for o in server.orders)   # CALL reversed
    assert ladders(bot)[0][:2] == ("won", 7)


def test_result_event_carries_level_staked_pnl_and_today(rsettings):
    server = FakeRealServer(results=["loss", "win"])
    out = Outbox()

    async def go():
        bot = await real_bot(rsettings, server, client=out)
        await ladder(bot, 1)
        assert await bot.flush_events()
        return bot

    bot = run(go())
    assert ladders(bot) == [("won", 1, 0.85)]
    assert [e["kind"] for e in out.events] == ["ladder_result"]
    e = out.events[0]
    assert (e["final_level"], e["staked"], e["pnl"], e["today_pnl"], e["opt_in_id"]) == (1, 3.18, 0.85, 0.85, 1)
    assert bot.s.db.execute("SELECT count(*) FROM real_events WHERE sent_utc IS NULL").fetchone()[0] == 0


def test_events_stay_queued_while_the_dashboard_is_down(rsettings):
    out = Outbox(fail=True)

    async def go():
        bot = await real_bot(rsettings, FakeRealServer(results=["win"]), client=out)
        await ladder(bot, 1)
        assert await bot.flush_events() is False
        out.fail = False
        assert await bot.flush_events() is True

    run(go())
    assert [e["kind"] for e in out.events] == ["ladder_result"]


def test_optional_daily_loss_stop_of_the_money_page_applies(rsettings):
    server = FakeRealServer(results=["loss"] * 20)

    async def go():
        bot = await real_bot(rsettings, server, rpayload(values={"max_level": 1, "daily_loss_stop": 3.0}))
        await ladder(bot, 1)            # 1 + 2.18 lost
        return bot, await ladder(bot, 2, "PUT")

    bot, second = run(go())
    assert second == "daily_stop" and len(server.orders) == 2


def test_switch_off_mid_ladder_lets_the_open_level_finish_then_stops(rsettings):
    server = FakeRealServer(results=["loss"] * 5)

    async def go():
        bot = await real_bot(rsettings, server)
        orig = bot._settle

        def settle_then_switch_off(*a, **kw):
            out = orig(*a, **kw)
            bot.sync.current = dash.parse_real_config(rpayload(enabled=False), ACC)
            return out

        bot._settle = settle_then_switch_off
        await ladder(bot, 1)
        bot._settle = orig
        return bot, await ladder(bot, 2, "PUT")

    bot, second = run(go())
    assert len(server.orders) == 1
    assert ladders(bot)[0][0] == "stopped_by_user" and second == "paused"
    assert events(bot)[0]["status"] == "stopped_by_user"


@pytest.mark.parametrize("how", ["off", "stale", "cache", "no_real", "host_off", "account_off"])
def test_fail_closed_places_no_order(rsettings, how):
    server = FakeRealServer(results=["win"])

    async def go():
        bot = await real_bot(rsettings, server, rpayload(enabled=how != "off"))
        if how == "stale":
            bot.sync.last_ok = time.monotonic() - real.CONFIG_MAX_AGE_S - 1
        elif how == "cache":
            bot.sync.source = "cache"
        elif how == "no_real":
            bot.sync.current = dataclasses.replace(bot.sync.current, real=None)
        elif how == "host_off":
            bot.cfg = dataclasses.replace(bot.cfg, real_trading_enabled=False)
        elif how == "account_off":
            bot.enabled = False
        return bot, await ladder(bot, 1)

    bot, status = run(go())
    assert status == "paused" and not server.orders and ladders(bot) == []
    assert bot.status_body()["state"] in ("paused", "disabled")


def test_status_reports_the_real_block_for_the_dashboard(rsettings):
    async def go():
        bot = await real_bot(rsettings, FakeRealServer())
        return bot.status_body()

    b = run(go())
    assert b["mode"] == "real" and b["demo_verified"] is False and b["state"] == "running"
    assert b["real"] == {"verified": True, "opted_in": True, "opt_in_id": 1, "refusal": None, "today_pnl": 0.0}
