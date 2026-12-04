"""Speed of /api/analytics on a synthetic 50,000-ladder database (Epic 7.7): the first all-time request (rows
loaded from the snapshot copy and every figure computed), a repeat (cached) and a request after the 60 s are up
(the old value at once while the refresh runs in the background). The first-request budget is loose so a busy
shared server does not flake; the measured times are printed for the report."""
import random
import sqlite3
import time

from fastapi.testclient import TestClient

from app.main import create_app
from conftest import T0, make_settings, signed_in
from po_demo.store import Store

N_LADDERS = 50_000
FIRST_BUDGET_S = 30.0
CACHED_BUDGET_S = 0.5


def build_big_db(path, n=N_LADDERS, seed=7):
    """n ladders over ~180 days: 49% direct wins, the rest won at MG1-MG7, a few full losses and skips; real-looking
    stakes and payouts, three channels, forty assets."""
    rnd = random.Random(seed)
    Store(str(path)).db.close()
    con = sqlite3.connect(path)
    assets = [f"{a}_otc" for a in ("EURUSD", "GBPJPY", "AUDCAD", "USDPKR", "BTCUSD", "#AAPL", "UKBrent", "XAUUSD")]
    assets += [f"PAIR{i}_otc" for i in range(32)]
    chans = ["PocketSignals", "Magic Trader", "Evelyn TYL Private"]
    lads, ords, sigs = [], [], []
    oid, bal = 0, 10_000.0
    for lid in range(1, n + 1):
        t = T0 + lid * 300
        payout = rnd.choice((80.0, 85.0, 88.0, 92.0))
        final = 0 if rnd.random() < 0.49 else min(7, 1 + int(rnd.expovariate(0.9)))
        lost_all = final == 7 and rnd.random() < 0.3
        status = "full_loss" if lost_all else ("low_payout" if rnd.random() < 0.03 else "won")
        stake, lost, pnl = 1.0, 0.0, 0.0
        levels = [] if status == "low_payout" else range(final + 1)
        for lv in levels:
            oid += 1
            win = lv == final and not lost_all
            r = round(stake * payout / 100, 2) if win else -stake
            ords.append((oid, lid, lv, 0, stake, payout, f"r{oid}", "settled", t + lv * 300, t + lv * 300 + 300,
                         "win" if win else "loss", r, bal, 1))
            bal += r
            pnl += r
            lost += stake
            stake = round((lost + payout / 100) / (payout / 100), 2)
        ch = chans[lid % 3]
        lads.append((lid, lid, ch.lower(), ch, rnd.choice(assets), rnd.choice(("CALL", "PUT")), t - 60, t, t - 150,
                     status, final if levels else None, round(pnl, 2), payout, t - 150, t, t + 2400, None, 1))
        sigs.append((lid, ch.lower(), ch, "scheduled", lid, t - 150, t, 1))
    con.executemany("INSERT INTO ladders(id,signal_id,chat_id,channel,asset,direction,channel_entry_utc,"
                    "aligned_entry_utc,seen_utc,status,final_level,pnl,payout_pct,created_utc,started_utc,ended_utc,"
                    "note,account_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", lads)
    con.executemany("INSERT INTO orders(id,ladder_id,level,attempt,stake,payout_pct,request_id,status,open_utc,"
                    "close_utc,result,pnl,balance_before,account_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ords)
    con.executemany("INSERT INTO signals_seen(signal_id,chat_id,channel,status,ladder_id,seen_utc,aligned_entry_utc,"
                    "account_id) VALUES (?,?,?,?,?,?,?,?)", sigs)
    con.commit()
    con.close()
    return str(path), len(ords)



def test_all_time_on_50k_ladders_is_fast_and_cached(tmp_path, signals_db, capsys):
    db, n_orders = build_big_db(tmp_path / "big" / "po_demo.db")
    c = TestClient(signed_in(create_app(make_settings(tmp_path, db, signals_db))))
    t = time.perf_counter()
    r = c.get("/api/analytics")
    first = time.perf_counter() - t
    assert r.status_code == 200 and r.json()["summary"]["ladders"]["total"] == N_LADDERS
    t = time.perf_counter()
    assert c.get("/api/analytics").status_code == 200
    cached = time.perf_counter() - t
    t = time.perf_counter()
    assert c.get("/api/analytics", params={"from": T0 + 100 * 86400}).status_code == 200
    ranged = time.perf_counter() - t
    c.app.state.analytics_cache.ttl_s = 0  # every value is now stale: served at once, refreshed in the background
    t = time.perf_counter()
    assert c.get("/api/analytics").json()["summary"]["ladders"]["total"] == N_LADDERS
    stale = time.perf_counter() - t
    cache = c.app.state.analytics_cache
    deadline = time.time() + 60
    while cache._refreshing and time.time() < deadline:
        time.sleep(0.1)
    assert not cache._refreshing
    with capsys.disabled():
        print(f"\n50k ladders / {n_orders} orders: first {first:.2f}s, cached {cached * 1000:.0f}ms, "
              f"stale while refreshing {stale * 1000:.0f}ms, new range (rows cached) {ranged:.2f}s")
    assert first < FIRST_BUDGET_S and cached < CACHED_BUDGET_S and stale < CACHED_BUDGET_S
