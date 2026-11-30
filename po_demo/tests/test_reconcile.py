"""Restart safety: open orders are settled from the server's deal lists, ladders are never continued,
and no level is ever placed twice."""
import asyncio
import sqlite3

import pytest
from conftest import T0, FakeClock, FakePOServer, make_bot, run
from po_demo.bot import LadderAbort
from po_demo.store import Store


def _ladder(s, sid, status="running", aligned=T0 + 300):
    return s.new_ladder(signal_id=sid, chat_id="3669697680", channel="Evelyn TYL Private", asset="EURUSD_otc",
                        direction="CALL", channel_entry_utc=T0 + 300, aligned_entry_utc=aligned, status=status)


def _order(s, lid, level, **kw):
    base = {"ladder_id": lid, "level": level, "attempt": 0, "stake": 1.0, "payout_pct": 85.0,
            "request_id": f"r-{lid}-{level}", "status": "settled", "open_utc": T0 + 300 * (level + 1),
            "expected_close_utc": T0 + 300 * (level + 2)}
    base.update(kw)
    return s.insert_order(**base)


def test_open_order_resumed_and_settled_without_new_orders(settings, guard):
    s = Store(settings.db_path)
    lid = _ladder(s, 1)
    _order(s, lid, 0, result="loss", pnl=-1.0)
    _order(s, lid, 1, stake=2.18, status="open", deal_id="OLD1")
    server = FakePOServer(opened_deals=[{"id": "OLD1", "isDemo": 1}])

    async def go():
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 700))
        await bot.reconcile()
        assert len(bot.tasks) == 1
        server.close_deal(server.sockets[0], "OLD1", "call", 2.18, "win")
        await asyncio.gather(*list(bot.tasks))
        return bot
    bot = run(go())
    lad = bot.s.ladder(lid)
    orders = bot.s.orders(lid)
    assert orders[1]["status"] == "settled" and orders[1]["result"] == "win"
    assert lad["status"] == "won" and lad["final_level"] == 1
    assert lad["pnl"] == pytest.approx(0.85)
    assert server.orders == []


def test_closed_while_down_and_lost_orders(settings, guard):
    s = Store(settings.db_path)
    a = _ladder(s, 1)
    _order(s, a, 0, status="open", deal_id="OLD2")
    b = _ladder(s, 2)
    _order(s, b, 0, status="sending", request_id="R-lost")
    c = _ladder(s, 3)   # running, nothing placed yet
    closed = [{"id": "OLD2", "openPrice": 1.1, "closePrice": 1.0, "command": 0, "amount": 1, "isDemo": 1}]
    server = FakePOServer(closed_deals=closed)

    async def go():
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 700))
        await bot.reconcile()
        assert not bot.tasks
        return bot
    bot = run(go())
    oa, ob = bot.s.orders(a)[0], bot.s.orders(b)[0]
    assert (oa["status"], oa["result"], oa["pnl"]) == ("settled", "loss", -1.0)
    assert ob["status"] == "unknown"
    assert [bot.s.ladder(x)["status"] for x in (a, b, c)] == ["interrupted"] * 3
    assert bot.s.ladder(a)["pnl"] == pytest.approx(-1.0)
    assert server.orders == []


def test_scheduled_ladders_respawned_or_missed(settings, guard):
    s = Store(settings.db_path)
    future = _ladder(s, 1, status="scheduled", aligned=T0 + 600)
    past = _ladder(s, 2, status="scheduled", aligned=T0)
    server = FakePOServer()

    async def go():
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 100))
        await bot.reconcile()
        n = len(bot.tasks)
        for t in list(bot.tasks):
            t.cancel()
        return bot, n
    bot, n = run(go())
    assert n == 1
    assert bot.s.ladder(future)["status"] == "scheduled"
    assert bot.s.ladder(past)["status"] == "missed_restart"
    assert server.orders == []


def test_level_cannot_be_inserted_twice(settings):
    s = Store(settings.db_path)
    lid = _ladder(s, 1)
    _order(s, lid, 0)
    with pytest.raises(sqlite3.IntegrityError):
        _order(s, lid, 0, request_id="another")


def test_bot_refuses_to_place_an_existing_level(settings, guard):
    server = FakePOServer()

    async def go():
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 300))
        lid = _ladder(bot.s, 1)
        _order(bot.s, lid, 0, status="open", deal_id="X")
        with pytest.raises(LadderAbort):
            await bot._place_and_settle(lid, 0, 0, "EURUSD_otc", "call", 1.0, 85.0, 100.0)
    run(go())
    assert server.orders == []
