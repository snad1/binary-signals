"""Ladder state machine end to end against the fake server: entry timing, win at level k, full loss,
tie repeat, cap, balance, payout floor, closed asset, signal classification, guard halt mid-ladder."""
import asyncio
import os

import pytest
from conftest import T0, FakeClock, FakePOServer, make_bot, make_signal, run
from po_demo import mg
from po_demo.guard import GuardError


async def _run_one(settings, guard, server, sig=None, clock=None, prep=None):
    bot = await make_bot(settings, server, guard, clock=clock or FakeClock(T0 + 60))
    if prep:
        prep(bot)
    status = bot.handle_signal(sig or make_signal())
    await asyncio.gather(*list(bot.tasks))
    lid = bot.s.signal((sig or make_signal()).id)["ladder_id"]
    lad = bot.s.ladder(lid) if lid else None
    orders = bot.s.orders(lid) if lid else []
    return bot, status, lad, orders


def test_win_at_level_0_on_next_boundary(settings, guard):
    server = FakePOServer(results=["win"])
    _, status, lad, orders = run(_run_one(settings, guard, server))
    assert status == "scheduled"
    assert lad["status"] == "won" and lad["final_level"] == 0
    assert lad["pnl"] == pytest.approx(0.85)
    assert lad["aligned_entry_utc"] == T0 + 300          # seen at T0+60 -> next 5-minute mark
    assert lad["channel_entry_utc"] == T0 + 300          # stated time, still ahead: used as entry
    assert [o["open_utc"] for o in orders] == [T0 + 300]
    sent = server.orders[0]
    assert sent["isDemo"] == 1 and sent["asset"] == "EURUSD_otc" and sent["action"] == "call"
    assert sent["time"] == 300 and sent["amount"] == 1.0


def test_win_at_level_2_next_level_right_after_result(settings, guard):
    server = FakePOServer(results=["loss", "loss", "win"])
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert [o["stake"] for o in orders] == [1.0, 2.18, 4.74]
    # Snad: first order on the 5-minute mark, each later level as soon as the result is in (~1 s later)
    assert [o["open_utc"] for o in orders] == [T0 + 300, T0 + 601, T0 + 902]
    assert [o["result"] for o in orders] == ["loss", "loss", "win"]
    assert lad["status"] == "won" and lad["final_level"] == 2
    assert lad["pnl"] == pytest.approx(0.85, abs=0.011)


def test_full_loss_after_level_7(settings, guard):
    server = FakePOServer(results=["loss"] * 8)
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert [o["stake"] for o in orders] == mg.ladder(1.0, 85)
    assert [o["level"] for o in orders] == list(range(8))
    assert lad["status"] == "full_loss" and lad["final_level"] == 7
    assert lad["pnl"] == pytest.approx(-427.16)
    assert len(server.orders) == 8


def test_tie_repeats_same_level_once(settings, guard):
    server = FakePOServer(results=["tie", "win"])
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert [(o["level"], o["attempt"], o["stake"]) for o in orders] == [(0, 0, 1.0), (0, 1, 1.0)]
    assert orders[1]["open_utc"] == T0 + 601
    assert lad["status"] == "won" and lad["final_level"] == 0


def test_second_tie_ends_ladder(settings, guard):
    server = FakePOServer(results=["loss", "tie", "tie"])
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert [(o["level"], o["attempt"]) for o in orders] == [(0, 0), (1, 0), (1, 1)]
    assert orders[1]["stake"] == orders[2]["stake"] == 2.18
    assert lad["status"] == "aborted" and "second tie" in lad["note"]


def test_exposure_cap_blocks_new_ladder(settings, guard):
    settings.exposure_cap = 5.0
    server = FakePOServer(results=["win"])

    def prep(bot):
        bot.exposure[999] = 4.5   # another ladder's open stake
    _, _, lad, orders = run(_run_one(settings, guard, server, prep=prep))
    assert lad["status"] == "capped"
    assert orders == [] and server.orders == []


def test_balance_must_cover_next_stake(settings, guard):
    server = FakePOServer(balance=1.5, results=["loss"])
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert len(orders) == 1
    assert lad["status"] == "aborted" and "balance" in lad["note"]


def test_low_payout_refused_before_any_order(settings, guard):
    server = FakePOServer(payout=55)
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert lad["status"] == "low_payout" and "payout" in lad["note"]
    assert orders == [] and server.orders == []


def test_entry_needs_80pct_payout_by_default(settings, guard):
    server = FakePOServer(payout=78)
    _, _, lad, _ = run(_run_one(settings, guard, server))
    assert lad["status"] == "low_payout" and "80% entry minimum" in lad["note"]
    assert server.orders == []


def test_ladder_cost_cap_skips_80pct(settings, guard):
    # At 80% a full 8-level ladder costs 524.68, over the default 500 cap.
    server = FakePOServer(payout=80)
    _, _, lad, _ = run(_run_one(settings, guard, server))
    assert lad["status"] == "too_costly" and "524.68" in lad["note"]
    assert server.orders == []


def test_limits_are_settings(settings, guard):
    settings.apply({"min_entry_payout_pct": 75, "max_ladder_cost": 900})
    server = FakePOServer(payout=78, results=["win"])
    _, _, lad, _ = run(_run_one(settings, guard, server))
    assert lad["status"] == "won" and len(server.orders) == 1


def test_closed_asset_not_traded(settings, guard):
    server = FakePOServer()
    sig = make_signal(asset="EURJPY")   # fake asset list has EURJPY_otc with tradable False
    _, _, lad, orders = run(_run_one(settings, guard, server, sig=sig))
    assert lad["status"] == "closed"
    assert orders == [] and server.orders == []


def test_signal_classification_with_late_skip(settings, guard):
    async def go():
        server = FakePOServer()
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        st = [
            bot.handle_signal(make_signal(1, asset="GBPNZD")),                      # no PO code
            bot.handle_signal(make_signal(2, entry=int(T0 - 7200))),                # posted 2 h after its time: late
            bot.handle_signal(make_signal(3, chat="3180705668")),                   # same trade elsewhere, on time
            bot.handle_signal(make_signal(4, chat="999")),                         # not a configured chat
            bot.handle_signal(make_signal(5, chat="1385109737", asset="USDPKR", direction="PUT")),
            bot.handle_signal(make_signal(6, direction="SIDEWAYS")),
        ]
        n_tasks = len(bot.tasks)
        for t in list(bot.tasks):
            t.cancel()
        return bot, st, n_tasks, server
    bot, st, n_tasks, server = run(go())
    assert st == ["no_equivalent", "late", "scheduled", "other_channel", "scheduled", "unparsed"]
    assert n_tasks == 2
    s2, s3, s5 = bot.s.signal(2), bot.s.signal(3), bot.s.signal(5)
    assert s2["ladder_id"] is None and s3["ladder_id"] is not None
    assert s2["aligned_entry_utc"] is None and s2["channel_entry_utc"] == T0 - 7200 and s2["status"] == "late"
    assert s5["channel"] == "PocketSignals" and s5["po_asset"] == "USDPKR_otc"
    assert bot.s.signal(4) is None
    assert server.orders == []


def test_poll_sets_watermark_first_then_trades_new_rows(settings, guard):
    async def go():
        server = FakePOServer()
        bot = await make_bot(settings, server, guard, rows=[make_signal(10)], clock=FakeClock(T0 + 60))
        first = await bot.poll_once()
        bot.src.rows.append(make_signal(11))
        second = await bot.poll_once()
        for t in list(bot.tasks):
            t.cancel()
        return bot, first, second
    bot, first, second = run(go())
    assert (first, second) == (0, 1)
    assert bot.s.signal(10) is None and bot.s.signal(11)["status"] == "scheduled"
    assert bot.s.meta("last_signal_id") == "11"


def test_real_account_deal_mid_ladder_halts(settings, guard):
    server = FakePOServer(results=["loss"], deal_is_demo=0)

    async def go():
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        bot.handle_signal(make_signal())
        with pytest.raises(GuardError):
            await asyncio.gather(*list(bot.tasks))
        return bot
    bot = run(go())
    assert os.path.exists(settings.halt_path)
    lad = bot.s.ladder(bot.s.signal(1)["ladder_id"])
    assert lad["status"] == "aborted" and lad["note"] == "demo guard halt"
    assert len(server.orders) == 1


def test_same_pair_from_two_sources_at_different_stated_times_is_one_ladder(settings, guard):
    # 2026-11-30 USDTHB_otc PUT: PocketSignals (aligned 11:45) and Evelyn TYL (stated 11:30, posted late)
    # opened two ladders on the same pair at the same time. While one runs, the same pair and direction
    # from another source (here stated for later) joins it instead of opening a second ladder.
    async def go():
        server = FakePOServer()
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        a = bot.handle_signal(make_signal(1, chat="1385109737", asset="EURUSD", direction="PUT", entry=int(T0 + 300), flags=["entry_aligned_5min"]))
        b = bot.handle_signal(make_signal(2, chat="3669697680", asset="EURUSD", direction="PUT", entry=int(T0 + 900)))
        c = bot.handle_signal(make_signal(3, chat="3669697680", asset="EURUSD", direction="CALL", entry=int(T0 + 900)))
        n = len(bot.tasks)
        for t in list(bot.tasks):
            t.cancel()
        return bot, (a, b, c), n
    bot, st, n = run(go())
    assert st == ("scheduled", "shared", "scheduled")   # opposite direction is a different trade
    assert bot.s.signal(1)["ladder_id"] == bot.s.signal(2)["ladder_id"]
    assert n == 2


def test_late_call_skipped_and_timeless_source_uses_next_mark(settings, guard):
    # Snad: a call posted at or after its own entry time (Evelyn AUD/USD 08:30 posted 08:38) is not traded;
    # PocketSignals gives no time, so it still starts on the next 5-minute mark after it is seen.
    async def go():
        server = FakePOServer()
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        late = bot.handle_signal(make_signal(1, asset="EURUSD", entry=int(T0)))
        just = bot.handle_signal(make_signal(2, asset="EURUSD", direction="PUT", entry=int(T0 + 60)))
        po = bot.handle_signal(make_signal(3, chat="1385109737", asset="EURUSD", entry=int(T0 + 300),
                                           flags=["entry_aligned_5min"]))
        later = bot.handle_signal(make_signal(4, asset="USDPKR", entry=int(T0 + 900)))
        for t in list(bot.tasks):
            t.cancel()
        return bot, (late, just, po, later)
    bot, st = run(go())
    assert st == ("late", "late", "scheduled", "scheduled")
    assert bot.s.ladder(bot.s.signal(3)["ladder_id"])["aligned_entry_utc"] == T0 + 300
    assert bot.s.ladder(bot.s.signal(4)["ladder_id"])["aligned_entry_utc"] == T0 + 900   # stated time kept


def test_running_ladder_places_next_level_at_low_payout(settings, guard):
    settings.hold_below_pct = 0   # the hold rule (next test) off: this checks the stake maths only
    # 2026-11-30 NZDUSD_otc: L0 and L1 lost at 80%, then the payout fell to 55% and the ladder was aborted
    # at -3.52. Snad: always trade the next gale. Level 2 is sized from the 55% so a win still recovers all.
    pays = iter([80, 80, 55, 55])

    def prep(bot):
        bot.c.payout = lambda asset: next(pays, 55)
        bot.cfg.max_ladder_cost = 100000   # Snad's live config: no cost cap
    server = FakePOServer(results=["loss", "loss", "win"], payout=80)
    _, _, lad, orders = run(_run_one(settings, guard, server, prep=prep))
    assert [o["level"] for o in orders] == [0, 1, 2]
    assert orders[2]["stake"] == mg.round_cents((1.0 + 2.25 + 0.55) / 0.55)
    assert lad["status"] == "won" and lad["final_level"] == 2


def test_running_ladder_waits_for_unknown_payout(settings, guard):
    seq = iter([85, None, None, 85])

    def prep(bot):
        bot.c.payout = lambda asset: next(seq, 85)
    server = FakePOServer(results=["loss", "win"])
    _, _, lad, orders = run(_run_one(settings, guard, server, prep=prep))
    assert [o["level"] for o in orders] == [0, 1] and lad["status"] == "won"


def test_incorrect_exptime_is_resent_a_few_seconds_later(settings, guard):
    # 2026-11-30 22:00:00 UTC: #AXP_otc and KESUSD_otc were refused with IncorrectExpTime and the ladders dropped.
    server = FakePOServer(results=["win"], reject=["IncorrectExpTime", "IncorrectExpTime"])
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert server.rejected == 2 and len(server.orders) == 1
    assert lad["status"] == "won" and len(orders) == 1
    assert orders[0]["open_utc"] == T0 + 300 + 2 * settings.exptime_retry_s


def test_incorrect_exptime_rollover_window_of_15_s_is_ridden_out(settings, guard):
    # 2026-12-18 22:00 UTC: ladder 2003 lost its level 5 because PO still refused at 22:00:09, after 3 retries.
    # Five refusals 3 s apart (15 s) must now be ridden out by the defaults.
    server = FakePOServer(results=["win"], reject=["IncorrectExpTime"] * 5)
    _, _, lad, orders = run(_run_one(settings, guard, server))
    assert server.rejected == 5 and len(server.orders) == 1
    assert lad["status"] == "won" and len(orders) == 1


def test_incorrect_exptime_retries_cover_about_a_minute(settings):
    assert settings.exptime_retries * settings.exptime_retry_s >= 60


def test_incorrect_exptime_gives_up_after_retries(settings, guard):
    n = settings.exptime_retries + 1
    server = FakePOServer(reject=["IncorrectExpTime"] * n)
    _, _, lad, _ = run(_run_one(settings, guard, server))
    assert server.rejected == n and server.orders == []
    assert lad["status"] == "aborted" and "IncorrectExpTime" in lad["note"]


def test_other_rejections_are_not_retried(settings, guard):
    server = FakePOServer(reject=["NotEnoughMoney"])
    _, _, lad, _ = run(_run_one(settings, guard, server))
    assert server.rejected == 1 and lad["status"] == "aborted"


def test_running_ladder_holds_below_70_and_resumes_on_a_later_mark(settings, guard):
    # Snad 2026-12-01: lost L0 and L1, payout drops under 70%: keep the losses, re-check every 5-minute mark,
    # carry on with level 2 once the payout is back at 70% or more.
    pays = iter([80, 80, 55, 60, 75])

    def prep(bot):
        bot.c.payout = lambda asset: next(pays, 75)
        bot.cfg.max_ladder_cost = 100000
    server = FakePOServer(results=["loss", "loss", "win"], payout=80)
    _, _, lad, orders = run(_run_one(settings, guard, server, prep=prep))
    assert [o["level"] for o in orders] == [0, 1, 2]
    assert orders[2]["stake"] == mg.round_cents((1.0 + 2.25 + 0.75) / 0.75)
    assert orders[2]["open_utc"] == T0 + 1500   # L1 result ~T0+902 at 55%, T0+1200 60%, T0+1500 75%: go
    assert orders[2]["open_utc"] % 300 == 0
    assert lad["status"] == "won" and "held" in lad["note"]


def test_hold_gives_up_after_hold_max_and_keeps_losses(settings, guard):
    settings.hold_max_s = 1800

    def prep(bot):
        seq = iter([80])
        bot.c.payout = lambda asset: next(seq, 50)
        bot.cfg.max_ladder_cost = 100000
    server = FakePOServer(results=["loss"], payout=80)
    _, _, lad, orders = run(_run_one(settings, guard, server, prep=prep))
    assert len(orders) == 1 and lad["status"] == "aborted" and "losses kept" in lad["note"]
    assert lad["pnl"] == -1.0
