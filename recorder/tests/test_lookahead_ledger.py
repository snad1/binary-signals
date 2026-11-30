"""Lookahead + ledger tests (offline: price sources are mocked)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bs import prices, pipeline, ledger  # noqa
from bs.store import load_config, connect, Events  # noqa

T = 1795000000  # decision time (UTC s)


def fake_get_factory(calls):
    """Binance mock that would happily return trades AFTER the requested time."""
    def _get(path, params, tries=4):
        calls.append((path, dict(params)))
        if path == "/api/v3/aggTrades":
            # includes a 'future' trade at end+1500ms that must never be used
            e = params["endTime"]
            return [{"a": 1, "p": "100.0", "T": e - 1500}, {"a": 2, "p": "101.0", "T": e},
                    {"a": 3, "p": "999.0", "T": e + 1500}]
        return []
    return _get


def test_binance_never_reads_after_t(monkeypatch):
    calls = []
    monkeypatch.setattr(prices, "_get", fake_get_factory(calls))
    r = prices.binance_price_at("BTCUSDT", T)
    assert r["price"] == 101.0 and r["data_ms"] <= T * 1000
    assert all(p["endTime"] <= T * 1000 for _, p in calls)


def test_audit_raises_on_future_data():
    with pytest.raises(AssertionError):
        prices._audit(T, T * 1000, T * 1000 + 1)
    with pytest.raises(AssertionError):
        prices._audit(T, T * 1000 + 5000, None)


def test_mt5_points_request_ends_at_t(monkeypatch):
    seen = {}

    def fake_call(req):
        seen["req"] = req
        return {"ok": True, "results": [{"tick": [(p["t"]) * 1000 - 200, 1.1, 1.1002], "m1": None} for p in req["points"]]}
    monkeypatch.setattr(prices, "mt5_call", fake_call)
    prices.configure({"mt5_server_offset": 2})
    r = prices.mt5_prices_at([("EURUSD", T)])
    assert seen["req"]["points"][0]["t"] == T + 7200          # server time = UTC+2
    assert r[0]["data_ms"] == T * 1000 - 200 and r[0]["price"] == 1.1


def test_end_to_end_checker_and_ledger(tmp_path, monkeypatch):
    cfg = load_config()
    cfg["paths"]["db"] = str(tmp_path / "t.db")
    con, ev = connect(cfg["paths"]["db"]), Events(str(tmp_path / "e.jsonl"))
    # price path: 100 at entry; step0 expiry 99 (loss for CALL), MG1 expiry 101 (win)
    path = {T: 100.0, T + 60: 99.0, T + 120: 101.0}

    def fake_price(sym, t):
        prices._audit(t, t * 1000, t * 1000)
        return {"price": path[t], "data_ms": t * 1000, "precision": "1s"}
    monkeypatch.setattr(prices, "binance_price_at", fake_price)
    import time as _t
    hhmm = _t.strftime("%H:%M", _t.gmtime(T - T % 60))
    T0 = T - T % 60
    path.clear(); path.update({T0: 100.0, T0 + 60: 99.0, T0 + 120: 101.0})
    pipeline.ingest(con, ev, cfg, "c", 1, T0 - 120, f"BTC/USDT CALL 1 min entry {hhmm} UTC, MG: up to 1 steps")
    pipeline.ingest(con, ev, cfg, "c", 2, T0 + 150, "✅ WIN direct", reply_to=1)  # channel misreports MG1 as direct
    assert pipeline.check_due(con, ev, cfg, now=T0 + 1000) == 1
    s = con.execute("SELECT * FROM signals").fetchone()
    assert (s["verified"], s["verified_step"], s["mismatch"]) == ("WIN", 1, 1)
    bal = ledger.rebuild(con, ev, cfg)
    # nomg: -10 ; mg: -10 + 21.76*0.85 = +8.50
    assert round(bal["nomg"], 2) == 990.00
    assert round(bal["mg"], 2) == 1008.50


def test_mg_stake_recovers():
    st = ledger.mg_stakes(10, 0.85, 2)
    assert round(st[1], 2) == 21.76
    assert round(st[2] * 0.85 - st[0] - st[1], 2) == 8.5
