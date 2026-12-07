"""Tournament mode (docs/tournament-mode.md): the kill switch, the demo lock left as it was, the dry run (unit and
full stack through the supervisor), and every guard of the live parts against a fake tournament server that speaks
a HYPOTHETICAL protocol, including the hostile cases (order or deal confirmed on the real balance, the balance
context switching to the real account). No network beyond 127.0.0.1, no live path, no real protocol."""
import ast
import asyncio
import json
import os
import pathlib
import sqlite3

import pytest
import test_workers
from conftest import (
    FAKE_TOURNAMENT_URL,
    REAL_AUTH,
    T0,
    TOURNAMENT_REF,
    FakeClock,
    FakeSource,
    FakeTournamentServer,
    connected,
    make_signal,
    run,
)
from test_dashboard_mode import payload
from test_workers import Rig, ladders, until

from po_demo import dashboard as dash
from po_demo import mg, money_rules, supervisor, tournament
from po_demo.config import Settings
from po_demo.guard import DemoGuard, GuardError
from po_demo.store import Store
from po_demo.tournament import (
    HALT_MARK,
    Money,
    TournamentBot,
    TournamentClient,
    TournamentGuard,
    TournamentGuardError,
    TournamentProtocol,
    replay,
)

# what the tests pretend the server does; the real fields are unknown until Snad's capture
TEST_PROTOCOL = TournamentProtocol(balance_match={"tournamentId": "{ref}"},
                                   order_fields={"isDemo": 0, "tournamentId": "{ref}"},
                                   confirm_match={"tournamentId": "{ref}"})
HOSTS = {"tournament.fake.test"}
mdash = test_workers.mdash            # fixtures shared with the worker tests
ssettings = test_workers.ssettings
PKG = pathlib.Path(tournament.__file__).parent


def halt_text(settings):
    with open(settings.halt_path) as f:
        return f.read()


async def tclient(server, settings, max_stake=25.0, protocol=TEST_PROTOCOL):
    g = TournamentGuard(settings.halt_path, protocol.resolve(TOURNAMENT_REF) if protocol else None, max_stake)
    c = TournamentClient(REAL_AUTH, g, (FAKE_TOURNAMENT_URL,), connect=server.connect, ready_timeout=2.0, hosts=HOSTS)
    await c.connect_once()
    return c


def tsettings(settings):
    settings.max_level, settings.max_ladder_cost, settings.min_entry_payout_pct = 4, 45.0, 70.0
    return settings


async def tbot(settings, server, max_stake=25.0, clock=None):
    c = await tclient(server, settings, max_stake)
    clock = clock or FakeClock(T0 + 60)
    server.clock = clock
    return TournamentBot(tsettings(settings), c, Store(settings.db_path), FakeSource(), clock, max_stake=max_stake)


async def one_ladder(bot):
    sig = make_signal()
    bot.handle_signal(sig)
    res = await asyncio.gather(*list(bot.tasks), return_exceptions=True)
    lid = bot.s.signal(sig.id)["ladder_id"]
    return bot.s.ladder(lid), bot.s.orders(lid), res


# ---------- kill switch and the demo lock ----------

def test_kill_switch_is_off_by_default_and_only_json_true_turns_it_on():
    assert Settings().tournament_enabled is False
    for v in ("true", 1, "1", None, False):
        assert Settings().apply({"tournament_enabled": v}).tournament_enabled is False
    assert Settings().apply({"tournament_enabled": True}).tournament_enabled is True


def test_supervisor_starts_no_tournament_worker_while_the_switch_is_off(tmp_path):
    s = Settings(root=str(tmp_path))
    sup = supervisor.Supervisor(s, client=None)
    rows = [{"id": 5, "kind": "tournament", "enabled": True, "has_session": False, "session_fingerprint": None},
            {"id": 7, "kind": "demo", "enabled": True, "has_session": True, "session_fingerprint": "f7"}]
    plan = sup.plan(rows)
    assert plan[5] == (None, "tournament mode is off (tournament_enabled is not true in config.json)")
    assert plan[7] == ("f7", None)
    s.tournament_enabled = True
    plan = sup.plan(rows + [{"id": 1, "kind": "tournament", "enabled": True},
                            {"id": 6, "kind": "tournament", "enabled": False}])
    assert plan[5] == ("tournament:5", None) and plan[7] == ("f7", None)
    assert "legacy" in plan[1][1] and "switched off" in plan[6][1]


def test_demo_worker_config_still_refuses_a_tournament_account():
    body = payload(kind="tournament")
    body["tournament"] = {"name": "Daily Free", "ref": None, "start_balance": 100.0, "max_stake": 25.0}
    with pytest.raises(dash.InvalidConfig, match="not demo"):
        dash.parse_config(body, body["account"]["id"])
    with pytest.raises(dash.RealAccountRefused):
        dash.parse_config(payload(kind="real"), payload()["account"]["id"])


def test_demo_lock_halts_on_a_tournament_balance_and_refuses_a_tournament_order(settings):
    g = DemoGuard(settings.halt_path)
    with pytest.raises(GuardError):
        g.check_incoming("successupdateBalance", {"balance": 100, "isDemo": 0, "tournamentId": TOURNAMENT_REF})
    os.unlink(settings.halt_path)
    frame_ = tournament.tournament_order_frame("EURUSD_otc", 1, "call", "r1", 300,
                                               TEST_PROTOCOL.resolve(TOURNAMENT_REF))
    with pytest.raises(GuardError, match="isDemo=0"):
        g.check_outgoing(frame_)


def test_demo_client_on_a_tournament_server_halts_before_any_order(settings, guard):
    server = FakeTournamentServer()

    async def go():
        with pytest.raises(GuardError):
            await connected(server, guard)
    run(go())
    assert os.path.exists(settings.halt_path) and server.orders == []


# ---------- tournament config ----------

def tpayload(**t):
    body = payload(kind="tournament", values=dict(money_rules.TOURNAMENT_DEFAULTS))
    body["tournament"] = {"name": "Daily Free", "ref": "777", "start_balance": 100.0, "max_stake": 25.0, **t}
    return body


def test_tournament_config_is_checked_as_a_whole():
    aid = payload()["account"]["id"]
    rc = dash.parse_tournament_config(tpayload(), aid)
    assert rc.tournament == {"name": "Daily Free", "ref": "777", "start_balance": 100.0, "max_stake": 25.0}
    assert rc.money["max_level"] == 4 and rc.money["max_ladder_cost"] == 45.0
    with pytest.raises(dash.InvalidConfig, match="max_stake"):
        dash.parse_tournament_config(tpayload(max_stake=26.0), aid)
    no_cap = tpayload()
    no_cap["money"]["values"]["max_ladder_cost"] = None
    with pytest.raises(dash.InvalidConfig, match="cost cap"):
        dash.parse_tournament_config(no_cap, aid)
    big_base = tpayload(max_stake=1.0)
    big_base["money"]["values"]["base_stake"] = 2.0
    with pytest.raises(dash.InvalidConfig, match="base_stake"):
        dash.parse_tournament_config(big_base, aid)
    missing = tpayload()
    del missing["tournament"]
    with pytest.raises(dash.InvalidConfig, match="tournament settings missing"):
        dash.parse_tournament_config(missing, aid)
    with pytest.raises(dash.InvalidConfig, match="not tournament"):
        dash.parse_tournament_config(payload(), aid)


def test_tournament_defaults_fit_a_t100_balance():
    d = money_rules.TOURNAMENT_DEFAULTS
    assert money_rules.validate(d) == {}
    assert money_rules.validate_tournament(d, 100.0, money_rules.TOURNAMENT_DEFAULT_MAX_STAKE) == {}
    assert mg.ladder(d["base_stake"], 85, d["max_level"]) == [1.0, 2.18, 4.74, 10.31, 22.44]
    assert mg.ladder_cost(d["base_stake"], 85, d["max_level"]) == pytest.approx(40.67)
    assert mg.ladder_cost(d["base_stake"], 85, d["max_level"]) <= d["max_ladder_cost"] < 100.0
    assert tournament.effective_max_stake(25, 5) == 5 and tournament.effective_max_stake(100, 100) == 25


# ---------- guards of the live parts (hypothetical protocol, fake server) ----------

def test_this_build_has_no_tournament_protocol_and_no_host():
    assert tournament.VERIFIED_PROTOCOL is None and tournament.TOURNAMENT_HOSTS == frozenset()
    g = TournamentGuard("/nonexistent/HALT", None, 25)
    with pytest.raises(TournamentGuardError, match="not a confirmed tournament host"):
        TournamentClient(REAL_AUTH, g, (FAKE_TOURNAMENT_URL,))


def test_without_a_verified_protocol_no_order_frame_can_leave(settings):
    g = TournamentGuard(settings.halt_path, None, 25)
    f = tournament.tournament_order_frame("EURUSD_otc", 1, "call", "r", 300, TEST_PROTOCOL.resolve("777"))
    with pytest.raises(TournamentGuardError, match="not verified"):
        g.check_outgoing(f)
    assert HALT_MARK in halt_text(settings)


def test_guard1_generic_order_path_halts_on_a_tournament_account(settings):
    server = FakeTournamentServer()

    async def go():
        c = await tclient(server, settings)
        with pytest.raises(TournamentGuardError, match="generic order path"):
            await c.place_order("EURUSD_otc", 1.0, "call", "r1", 300, 5)
    run(go())
    assert server.orders == [] and "generic order path" in halt_text(settings)


def test_guard2_order_refused_when_the_server_last_spoke_of_the_real_balance(settings):
    server = FakeTournamentServer()

    async def go():
        c = await tclient(server, settings)
        assert c.demo_ok and c.balance == 100.0 and c.guard.context == "tournament"
        server.sockets[0].push_event("successupdateBalance", {"balance": 50.0, "isDemo": 0})
        await until(lambda: c.guard.context == "other")
        assert not c.demo_ok and c.balance == 100.0   # the real balance is never taken as the tournament's
        with pytest.raises(TournamentGuardError, match="not the tournament balance"):
            await c.place_tournament_order("EURUSD_otc", 1.0, "call", "r1", 300, 5)
    run(go())
    assert server.orders == [] and "not the tournament balance" in halt_text(settings)


def test_guard2_no_ready_connection_when_the_real_balance_comes_last(settings):
    server = FakeTournamentServer(last_balance="real")

    async def go():
        with pytest.raises(ConnectionError):
            await tclient(server, settings)
    run(go())
    assert server.orders == []


def test_guard3_order_confirmed_on_the_real_balance_halts_the_worker_for_good(settings):
    server = FakeTournamentServer(confirm_on_real=True)

    async def go():
        bot = await tbot(settings, server)
        lad, orders, res = await one_ladder(bot)
        return bot, lad, orders, res
    bot, lad, orders, res = run(go())
    assert len(server.orders) == 1 and server.orders[0]["tournamentId"] == TOURNAMENT_REF
    assert any(isinstance(r, TournamentGuardError) for r in res)
    assert lad["status"] == "aborted" and orders[0]["status"] == "failed"
    text = halt_text(settings)
    assert HALT_MARK in text and "not on the tournament balance" in text
    assert bot.status_body()["tournament_guard"] and bot.status_body()["demo_verified"] is False
    # it stays stopped: a new guard refuses to start while the HALT file is there
    with pytest.raises(TournamentGuardError, match="HALT file present"):
        TournamentGuard(settings.halt_path, None, 25).refuse_if_halted()


def test_guard3_closed_deal_on_the_real_balance_halts(settings):
    server = FakeTournamentServer(close_on_real=True)

    async def go():
        bot = await tbot(settings, server)
        return await one_ladder(bot)
    lad, orders, res = run(go())
    assert any(isinstance(r, TournamentGuardError) for r in res)
    assert lad["status"] == "aborted" and len(server.orders) == 1
    assert "successcloseOrder is not on the tournament balance" in halt_text(settings)


def test_guard4_stake_above_the_max_stops_the_ladder_before_it_is_sent(settings):
    server = FakeTournamentServer(results=["loss", "loss", "win"])

    async def go():
        bot = await tbot(settings, server, max_stake=3.0)
        return await one_ladder(bot)
    lad, orders, _ = run(go())
    assert [o["amount"] for o in server.orders] == [1.0, 2.18]   # MG2 (4.74) is above T3: never sent
    assert [o["stake"] for o in orders] == [1.0, 2.18]
    assert lad["status"] == "aborted" and "above the max stake per order" in lad["note"]
    assert not os.path.exists(settings.halt_path)


def test_guard4_backstop_halts_a_direct_oversized_order(settings):
    server = FakeTournamentServer()

    async def go():
        c = await tclient(server, settings, max_stake=5.0)
        with pytest.raises(TournamentGuardError, match="above the max stake"):
            await c.place_tournament_order("EURUSD_otc", 5.01, "call", "r1", 300, 5)
    run(go())
    assert server.orders == []
    g = TournamentGuard(settings.halt_path, TEST_PROTOCOL.resolve(TOURNAMENT_REF), 5.0)
    big = tournament.tournament_order_frame("EURUSD_otc", 9, "call", "r", 300, g.protocol)
    with pytest.raises(TournamentGuardError, match="above the max stake"):
        g.check_outgoing(big)


def test_targeted_ladder_on_the_tournament_balance(settings):
    server = FakeTournamentServer(results=["loss", "loss", "win"])

    async def go():
        bot = await tbot(settings, server)
        return await one_ladder(bot)
    lad, orders, _ = run(go())
    assert lad["status"] == "won" and lad["final_level"] == 2 and lad["pnl"] == pytest.approx(0.85, abs=0.011)
    assert all(o["isDemo"] == 0 and o["tournamentId"] == TOURNAMENT_REF for o in server.orders)
    assert [o["amount"] for o in server.orders] == [1.0, 2.18, 4.74]
    assert not os.path.exists(settings.halt_path)


def test_outgoing_allowlist_refuses_rebuy_join_and_other_messages(settings):
    g = TournamentGuard(settings.halt_path, TEST_PROTOCOL.resolve(TOURNAMENT_REF), 25)
    for ok in ("2", "3", "40", '42["ps"]', REAL_AUTH):
        g.check_outgoing(ok)
    for bad in ('42["tournaments/rebuy",{"id":"777"}]', '42["rebuy",{}]', '42["tournaments/join",{"id":1}]',
                '42["openPendingOrder",{"isDemo":0,"tournamentId":"777"}]', '42["changeBalance",{"isDemo":0}]',
                '42["td/refill"]', "42not json", '42["openOrder",{"amount":1,"isDemo":0}]'):
        with pytest.raises(TournamentGuardError):
            g.check_outgoing(bad)


def test_no_rebuy_or_join_message_exists_in_the_bot_code():
    """Every short string constant in the bot's code (event names and the like, not docstrings) is free of
    re-buy, join and balance-switch words, and the only outgoing events a tournament socket may send are ps, auth
    and openOrder."""
    assert tournament.ALLOWED_OUTGOING == ("ps", "auth", "openOrder")
    banned = ("rebuy", "re-buy", "buyin", "buy-in", "join", "refill", "changebalance", "switchbalance")
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text())
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs \
                    and len(n.value) < 40 and " " not in n.value:
                assert not any(b in n.value.lower() for b in banned), (path.name, n.value)


# ---------- dry run: replay ----------

M = Money(base=1.0, max_level=4, min_payout_pct=60.0, min_entry_payout_pct=70.0, max_ladder_cost=45.0, max_stake=25.0)


def demo_orders(results, pct=85.0):
    stakes = mg.ladder(1.0, pct, 7)
    return [{"level": k, "attempt": 0, "stake": stakes[k], "payout_pct": pct, "result": r, "status": "settled",
             "open_utc": T0 + 300 * (k + 1), "close_utc": T0 + 300 * (k + 2)} for k, r in enumerate(results)]


def test_replay_win_at_mg2_uses_the_demo_results_and_payouts():
    rp = replay("won", demo_orders(["loss", "loss", "win"]), M, 100.0)
    assert rp.status == "won" and rp.final_level == 2 and rp.pnl == pytest.approx(0.85, abs=0.011)
    assert [o["stake"] for o in rp.orders] == [1.0, 2.18, 4.74]
    assert [o["balance_before"] for o in rp.orders] == [100.0, 99.0, 96.82]


def test_replay_full_loss_stops_at_the_tournament_depth():
    rp = replay("full_loss", demo_orders(["loss"] * 8), M, 100.0)
    assert rp.status == "full_loss" and rp.final_level == 4 and len(rp.orders) == 5
    assert rp.pnl == pytest.approx(-40.67)


def test_replay_waits_while_the_demo_ladder_runs():
    rp = replay("running", demo_orders(["loss", None]), M, 100.0)
    assert rp.status is None and len(rp.orders) == 2 and rp.orders[1]["result"] is None
    assert replay("scheduled", [], M, 100.0).status is None


def test_replay_stops_at_the_max_stake_and_when_the_balance_is_used_up():
    rp = replay("won", demo_orders(["loss", "loss", "loss", "win"]), Money(**{**M.__dict__, "max_stake": 5.0}), 100)
    assert rp.status == "aborted" and "above the max stake" in rp.note and len(rp.orders) == 3
    assert rp.pnl == pytest.approx(-7.92)
    rp = replay("won", demo_orders(["loss", "loss", "win"]), M, 3.0)
    assert rp.status == "aborted" and "tournament balance used up" in rp.note
    assert replay("won", demo_orders(["win"]), M, 0.5).status == "no_balance"


def test_replay_entry_rules_and_demo_ladders_that_never_started():
    assert replay("won", demo_orders(["win"], pct=65.0), M, 100).status == "low_payout"
    assert replay("won", demo_orders(["win"], pct=72.0), Money(**{**M.__dict__, "max_ladder_cost": 20.0}),
                  100).status == "too_costly"
    assert replay("capped", [], M, 100).status == "capped"
    rp = replay("interrupted", demo_orders(["loss"]), M, 100)
    assert rp.status == "aborted" and "before MG1" in rp.note and rp.pnl == -1.0


def test_replay_tie_repeats_once():
    o = demo_orders(["tie", "win"])
    o[1].update(level=0, attempt=1)
    rp = replay("won", o, M, 100)
    assert rp.status == "won" and [(x["level"], x["attempt"]) for x in rp.orders] == [(0, 0), (0, 1)]


# ---------- dry run: full stack through the supervisor ----------

@pytest.fixture
def tssettings(ssettings):
    ssettings.tournament_enabled = True
    ssettings.tournament_shadow_account_id = 7
    return ssettings


def tq(rig, aid, sql, args=()):
    return rig.q(aid, sql, args)


def test_dry_run_mirrors_the_demo_ladder_in_t_units_without_any_socket(tssettings, mdash):
    mdash.add(7, "demo-session-7")
    mdash.add(9, None, kind="tournament")
    rig = Rig(tssettings, results={7: ["loss", "loss", "win"]})

    async def go():
        t = asyncio.create_task(rig.sup.run())
        try:
            await until(lambda: rig.watermarked(7))
            await until(lambda: os.path.exists(rig.db(9)) and bool(
                tq(rig, 9, "SELECT v FROM meta WHERE k='shadow_rowid'")))
            rig.signal(101)
            await until(lambda: any(r[2] == "won" for r in ladders(rig, 9)), timeout=15)
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
    run(go())
    demo = ladders(rig, 7)
    dry = ladders(rig, 9)
    assert demo[0][2] == "won" and dry[0][2] == "won" and dry[0][3] == 2
    assert dry[0][4] == pytest.approx(0.85, abs=0.011) and dry[0][5] == 9
    orders = tq(rig, 9, "SELECT level, stake, status, result, request_id, deal_id, balance_before FROM orders "
                        "ORDER BY level")
    assert [o[1] for o in orders] == [1.0, 2.18, 4.74] and {o[2] for o in orders} == {"dry"}
    assert all(o[4] is None and o[5] is None for o in orders)       # nothing was ever sent
    assert [o[6] for o in orders] == [100.0, 99.0, 96.82]
    assert tq(rig, 9, "SELECT v FROM meta WHERE k='mode'") == [("dry",)]
    # only the demo worker ever opened a Pocket Option socket, and the tournament session was never asked for
    assert set(rig.servers) == {7} and 9 not in mdash.session_fetches
    st = mdash.statuses[9][-1]
    assert st["mode"] == "dry" and st["connected"] is False and st["demo_verified"] is False
    assert st["balance"] == pytest.approx(100.85, abs=0.011)


def test_dry_run_full_loss_stops_at_mg4(tssettings, mdash):
    mdash.add(7, "demo-session-7")
    mdash.add(9, None, kind="tournament")
    rig = Rig(tssettings, results={7: ["loss"] * 8})

    async def go():
        t = asyncio.create_task(rig.sup.run())
        try:
            await until(lambda: rig.watermarked(7))
            await until(lambda: os.path.exists(rig.db(9)) and bool(
                tq(rig, 9, "SELECT v FROM meta WHERE k='shadow_rowid'")))
            rig.signal(102)
            await until(lambda: any(r[2] == "full_loss" for r in ladders(rig, 9)), timeout=15)
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
    run(go())
    dry = ladders(rig, 9)[0]
    assert dry[2] == "full_loss" and dry[3] == 4 and dry[4] == pytest.approx(-40.67)


def test_kill_switch_off_means_no_tournament_token_and_no_worker(ssettings, mdash):
    mdash.add(7, "demo-session-7")
    mdash.add(9, None, kind="tournament")
    rig = Rig(ssettings)

    async def go():
        t = asyncio.create_task(rig.sup.run())
        try:
            await until(lambda: rig.watermarked(7))
            await asyncio.sleep(0.3)
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
    run(go())
    assert 9 not in mdash.token_requests and 9 not in rig.sup.workers
    assert not os.path.exists(rig.db(9))


def test_tournament_worker_with_a_halt_file_is_refused_and_reports_the_guard(tssettings, mdash):
    mdash.add(9, None, kind="tournament")
    d = os.path.dirname(Rig(tssettings).db(9))
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "HALT"), "w") as f:
        f.write(f"{int(T0)} {HALT_MARK}: successopenOrder is not on the tournament balance\n")
    rig = Rig(tssettings)

    async def go():
        t = asyncio.create_task(rig.sup.run())
        try:
            await until(lambda: 9 in rig.sup.refused)
            await asyncio.sleep(0.3)
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
    run(go())
    assert rig.sup.refused[9][1] == "TournamentGuardError"
    assert mdash.token_requests.count(9) == 1   # not restarted
    st = mdash.statuses[9][-1]
    assert st["halted"] is True and "HALT file present" in st["tournament_guard"]


def test_supervisor_check_lists_tournament_accounts_as_dry_runs(tssettings, mdash, monkeypatch, capsys):
    mdash.add(9, None, kind="tournament")
    with open(os.path.join(tssettings.root, "config.json"), "w") as f:
        json.dump({"settings_source": "dashboard", "bot_mode": "supervisor", "dashboard_url": mdash.url,
                   "tournament_enabled": True}, f)
    monkeypatch.setenv("PO_DEMO_ROOT", tssettings.root)
    from po_demo import bot as botmod
    assert botmod.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "account 9 (tournament): would run a DRY RUN" in out


def test_dry_run_never_opens_sqlite_for_writing_on_the_demo_database(tmp_path):
    """The dry run reads the demo database with mode=ro only."""
    demo = tmp_path / "demo.db"
    Store(str(demo), 7).db.close()
    con = tournament._ro(str(demo))
    with pytest.raises(sqlite3.OperationalError):
        con.execute("INSERT INTO meta VALUES('x','y')")
    con.close()
