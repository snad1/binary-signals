"""Flexible expiry (each signal's own expiry, entries on marks of that expiry) and the per-ladder Live page controls
(cancel, finish this level then stop, continue). Fake clock and fake Pocket Option server only."""
import asyncio
import calendar

import pytest
from conftest import T0, FakeClock, FakePOServer, make_bot, run
from po_demo import dashboard as dash
from po_demo import mg, money_rules, report
from po_demo.config import Settings
from po_demo.signals import Signal

PS = "1385109737"   # PocketSignals: no entry time, so the entry is the next mark of the expiry


def U(h, mi, s=0, day=4):
    return calendar.timegm((2026, 12, day, h, mi, s))


@pytest.mark.parametrize("step,seen,want", [
    (60, U(12, 46, 10), U(12, 47)),
    (60, U(12, 46, 59) + 0.5, U(12, 48)),        # under 1 s left: the mark after
    (120, U(9, 38), U(9, 40)),                    # even minutes, never the mark it arrives on
    (120, U(9, 39), U(9, 40)),
    (180, U(9, 17), U(9, 18)),                    # multiples of 3 minutes from :00
    (180, U(9, 18, 0), U(9, 21)),
    (300, U(9, 16), U(9, 20)),                    # the old 5-minute rule is unchanged
    (300, U(9, 10), U(9, 15)),
    (360, U(9, 1), U(9, 6)),
    (900, U(9, 16), U(9, 30)),
    (1800, U(9, 31), U(10, 0)),
    (3600, U(9, 1), U(10, 0)),                    # 1 h: the next full hour
    (3600, U(23, 30), U(0, 0, day=5)),            # crosses midnight
    (30, U(9, 0, 10), U(9, 0, 30)),               # S30
    (420, U(23, 58), U(0, 0, day=5)),             # 7 min does not divide a day: midnight restarts the marks
    (420, U(0, 0, day=5), U(0, 7, day=5)),
])
def test_expiry_boundary_table(step, seen, want):
    assert mg.expiry_boundary(seen, step) == want
    assert (want - (want // 86400) * 86400) % step == 0


def test_expiry_boundary_equals_old_rule_for_5_min():
    for t in range(int(T0), int(T0) + 3 * 86400, 37):
        assert mg.expiry_boundary(t + 0.25, 300) == mg.next_boundary(t + 0.25, 300)


def sig(sid=1, expiry=60, flags=("entry_aligned",), asset="EURUSD", direction="CALL"):
    return Signal(sid, PS, asset, asset, "otc", direction, expiry, int(T0), [], list(flags))


def signal_mode(settings):
    settings.expiry_mode = "signal"
    settings.max_ladder_cost = settings.exposure_cap = 100000
    return settings


async def _one(settings, guard, server, s, start=T0 + 16, prep=None, controls=None):
    bot = await make_bot(settings, server, guard, clock=FakeClock(start))
    if prep:
        prep(bot)
    status = bot.handle_signal(s)
    lid = bot.s.signal(s.id)["ladder_id"]
    if controls is not None and lid is not None:
        bot.controls = dash.Controls(ladders={lid: controls})
    await asyncio.gather(*list(bot.tasks))
    lad = bot.s.ladder(lid) if lid else None
    return bot, status, lad, bot.s.orders(lid) if lid else []


@pytest.mark.parametrize("expiry,first", [(60, T0 + 60), (120, T0 + 120), (180, T0 + 180), (300, T0 + 300),
                                          (900, T0 + 900), (3600, T0 + 3600)])
def test_signal_expiry_sets_entry_mark_and_order_length(settings, guard, expiry, first):
    server = FakePOServer(results=["loss", "win"])
    bot, status, lad, orders = run(_one(signal_mode(settings), guard, server, sig(expiry=expiry)))
    assert status == "scheduled" and lad["status"] == "won"
    assert (lad["expiry_s"], lad["expiry_source"], lad["aligned_entry_utc"]) == (expiry, "signal", first)
    assert [o["time"] for o in server.orders] == [expiry, expiry]
    assert orders[0]["open_utc"] == first and orders[0]["expected_close_utc"] == first + expiry
    # the next level goes in straight after the result, about 1 s after the first order's expiry
    assert orders[1]["open_utc"] == first + expiry + 1


def test_channel_default_is_used_when_the_post_states_no_expiry(settings, guard):
    server = FakePOServer(results=["win"])
    _, _, lad, _ = run(_one(signal_mode(settings), guard, server,
                            sig(expiry=180, flags=("entry_aligned", "expiry_defaulted"))))
    assert (lad["expiry_s"], lad["expiry_source"], lad["aligned_entry_utc"]) == (180, "channel", T0 + 180)


def test_money_override_forces_one_length(settings, guard):
    settings = signal_mode(settings)
    settings.expiry_mode, settings.expiry_s = "fixed", 300
    server = FakePOServer(results=["win"])
    _, _, lad, _ = run(_one(settings, guard, server, sig(expiry=60)))
    assert (lad["expiry_s"], lad["expiry_source"], lad["aligned_entry_utc"]) == (300, "money", T0 + 300)
    assert server.orders[0]["time"] == 300


def test_file_mode_keeps_5_minutes_whatever_the_signal_says(settings, guard):
    assert Settings().expiry_mode == "fixed"
    settings.max_ladder_cost = settings.exposure_cap = 100000
    server = FakePOServer(results=["win"])
    _, _, lad, _ = run(_one(settings, guard, server, sig(expiry=60)))
    assert (lad["expiry_s"], lad["aligned_entry_utc"]) == (300, T0 + 300) and server.orders[0]["time"] == 300


def test_expiry_pocket_option_refuses_is_skipped(settings, guard):
    server = FakePOServer()
    bot, status, lad, _ = run(_one(signal_mode(settings), guard, server, sig(expiry=5 * 3600)))
    assert status == "bad_expiry" and lad is None and server.orders == []
    assert "outside" in bot.s.signal(1)["note"]


def test_stated_time_source_keeps_its_time_and_uses_the_signal_expiry(settings, guard):
    server = FakePOServer(results=["win"])
    s = Signal(1, "1940077808", "EURUSD", "EURUSD", "otc", "CALL", 120, int(T0 + 420), [], [])
    _, _, lad, _ = run(_one(signal_mode(settings), guard, server, s))
    assert (lad["aligned_entry_utc"], lad["expiry_s"]) == (T0 + 420, 120) and server.orders[0]["time"] == 120


def test_hold_rechecks_on_marks_of_the_ladder_expiry(settings, guard):
    pays = iter([80, 55, 75])

    def prep(bot):
        bot.c.payout = lambda asset: next(pays, 75)
    server = FakePOServer(results=["loss", "win"])
    _, _, lad, orders = run(_one(signal_mode(settings), guard, server, sig(expiry=60), prep=prep))
    # L0 at T0+60, result T0+121 at 55%: hold, re-check on the next minute mark T0+180 at 75%: go
    assert orders[1]["open_utc"] == T0 + 180 and lad["status"] == "won"


def test_cancel_scheduled_ladder_places_nothing(settings, guard):
    server = FakePOServer()
    _, _, lad, orders = run(_one(signal_mode(settings), guard, server, sig(), controls="cancel"))
    assert lad["status"] == "cancelled_by_user" and lad["pnl"] == 0 and orders == [] and server.orders == []


def test_finish_this_level_then_stop_after_a_loss(settings, guard):
    server = FakePOServer(results=["loss", "win"])
    _, _, lad, orders = run(_one(signal_mode(settings), guard, server, sig(), controls="stop_after_level"))
    assert lad["status"] == "stopped_by_user" and lad["pnl"] == -1.0 and lad["final_level"] == 0
    assert len(orders) == 1 and orders[0]["status"] == "settled"


def test_finish_this_level_then_stop_keeps_a_win(settings, guard):
    server = FakePOServer(results=["win"])
    _, _, lad, _ = run(_one(signal_mode(settings), guard, server, sig(), controls="stop_after_level"))
    assert lad["status"] == "won"


def test_cancel_holding_ladder_keeps_losses_and_frees_the_slot(settings, guard):
    calls = {"n": 0}

    def prep(bot):
        def payout(asset):
            calls["n"] += 1
            if calls["n"] == 3:   # while holding at level 1
                bot.controls = dash.Controls(ladders={1: "cancel"})
            return 80 if calls["n"] == 1 else 50
        bot.c.payout = payout
    server = FakePOServer(results=["loss"])
    bot, _, lad, orders = run(_one(signal_mode(settings), guard, server, sig(), prep=prep))
    assert lad["status"] == "stopped_by_user" and lad["pnl"] == -1.0 and len(orders) == 1
    assert bot.exposure == {} and bot.s.find_ladder("EURUSD_otc", "CALL", 0, 0) is None   # slot freed
    assert report.STOPPED[-2:] == ("cancelled_by_user", "stopped_by_user")


class BlockingClock(FakeClock):
    """Time stands still and sleeping never ends: only a control can wake a waiting ladder."""

    async def sleep_until(self, t):
        await asyncio.Event().wait()


def test_cancel_wakes_a_waiting_ladder_at_once(settings, guard):
    async def go():
        bot = await make_bot(signal_mode(settings), FakePOServer(), guard, clock=BlockingClock(T0 + 16))
        bot.handle_signal(sig())
        task = next(iter(bot.tasks))
        await asyncio.sleep(0.05)
        assert bot.s.ladder(1)["status"] == "scheduled"
        bot.apply_remote(bot.cfg, dash.Controls(ladders={1: "stop_after_level"}, ladder_version=1), "v")
        await asyncio.sleep(0.05)
        assert not task.done()   # "finish this level" never starts a ladder early
        bot.apply_remote(bot.cfg, dash.Controls(ladders={1: "cancel"}, ladder_version=2), "v")
        await asyncio.wait_for(task, 2)
        return bot
    bot = run(go())
    assert bot.s.ladder(1)["status"] == "cancelled_by_user"
    assert bot.status_body()["applied_ladder_control_version"] == 2


def test_continue_lets_the_ladder_carry_on(settings, guard):
    # "continue" is sent as no item for the ladder, so it runs normally
    server = FakePOServer(results=["loss", "win"])
    _, _, lad, orders = run(_one(signal_mode(settings), guard, server, sig()))
    assert lad["status"] == "won" and len(orders) == 2


def _payload(**extra):
    p = {"schema": 1, "version": "abcd000000000001", "account": {"id": 3, "kind": "demo", "enabled": True},
         "channels": {PS: "PocketSignals"},
         "money": {"version": 1, "values": {k: v for k, v in money_rules.DEFAULTS.items() if k != "expiry_mode"}},
         "controls": {"version": 0, "new_ladders": "allowed", "stop_after_current": False, "halt_clear": None}}
    p.update(extra)
    return p


def test_parse_config_old_dashboard_means_fixed_expiry_and_no_ladder_controls():
    rc = dash.parse_config(_payload(), 3)
    assert rc.money["expiry_mode"] == "fixed" and rc.controls.ladders == {} and rc.controls.ladder_version == 0


def test_parse_config_reads_ladder_controls_and_expiry_mode():
    p = _payload(ladder_controls={"version": 4, "items": [{"ladder_id": 9, "action": "cancel"},
                                                          {"ladder_id": 11, "action": "stop_after_level"}]})
    p["money"]["values"]["expiry_mode"] = "signal"
    rc = dash.parse_config(p, 3)
    assert rc.controls.ladders == {9: "cancel", 11: "stop_after_level"} and rc.controls.ladder_version == 4
    assert rc.money["expiry_mode"] == "signal"
    for bad in ({"version": 1, "items": [{"ladder_id": "9", "action": "cancel"}]},
                {"version": 1, "items": [{"ladder_id": 9, "action": "sell"}]}, {"items": []}):
        with pytest.raises(dash.InvalidConfig):
            dash.parse_config(_payload(ladder_controls=bad), 3)
    p["money"]["values"]["expiry_mode"] = "auto"
    with pytest.raises(dash.InvalidConfig):
        dash.parse_config(p, 3)


def test_old_database_gets_the_expiry_columns(settings):
    import sqlite3

    from po_demo.store import Store
    Store(settings.db_path).db.close()
    con = sqlite3.connect(settings.db_path)
    con.executescript("ALTER TABLE ladders DROP COLUMN expiry_source; ALTER TABLE ladders DROP COLUMN expiry_s; "
                      "INSERT INTO ladders(status) VALUES('won');")
    con.close()
    s = Store(settings.db_path)
    assert s.ladder(1)["expiry_s"] is None and s.ladder(1)["status"] == "won"
