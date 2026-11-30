#!/usr/bin/env python3
"""END-TO-END SYNTHETIC TEST (no Telegram needed).

Generates 300 synthetic signals (random direction => expected win rate ~50%) over the last 14 days on
real assets (BTCUSDT, ETHUSDT via Binance; EURUSD, GBPUSD, XAUUSD via MT5 read-only), renders them as
Telegram-style messages in 6 sample formats, adds fake channel 'result' posts (deliberately biased:
~70% claimed WIN, so the mismatch counter must light up), 15 weekend OTC signals and some noise, then
runs parser -> checker (real prices) -> paper ledger -> report.  Uses a separate DB: data/synthetic.db
"""
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs import pipeline, prices, ledger, report  # noqa
from bs.store import load_config, connect, Events  # noqa

BASE = os.path.dirname(os.path.abspath(__file__))
rng = random.Random(int(os.environ.get("SEED", "20261128")))

ASSETS = {"BTCUSDT": ["BTC/USDT", "BTCUSDT", "BTC/USD"], "ETHUSDT": ["ETH/USDT", "ETH/USD"],
          "EURUSD": ["EUR/USD", "EURUSD"], "GBPUSD": ["GBP/USD", "GBPUSD"], "XAUUSD": ["XAU/USD", "XAUUSD"]}
WORDS = [("CALL", "PUT"), ("BUY", "SELL"), ("UP", "DOWN"), ("COMPRA", "VENDA")]


def hm(ts, off_h):
    return time.strftime("%H:%M", time.gmtime(ts + off_h * 3600))


def fx_ok(ts, span):
    for t in (ts, ts + span):
        g = time.gmtime(t)
        if g.tm_wday >= 5 or (g.tm_wday == 4 and g.tm_hour >= 20):
            return False
        mins = g.tm_hour * 60 + g.tm_min
        if mins < 60 or mins > 20 * 60 + 30:  # skip rollover / thin hours
            return False
    return True


def render(fmt, disp, d, exp_m, entry, mg):
    up = d == "CALL"
    w = rng.choice(WORDS)
    dw = w[0] if up else w[1]
    if fmt == 0:
        lines = ["🔔 NEW SIGNAL 🔔", f"💹 {disp}", f"⏰ Entry: {hm(entry, 0)} UTC", f"⌛ Expiry: {exp_m} min",
                 ("🟢 " if up else "🔴 ") + dw]
        lines += [f"🔁 Martingale {k}: {hm(entry + k * exp_m * 60, 0)}" for k in range(1, mg + 1)]
        return "\n".join(lines)
    if fmt == 1:
        s = f"{disp} {dw} {exp_m} min, entry {hm(entry, 0)}"
        if mg:
            s += ", if loss " + ", ".join(f"Martingale {k} at {hm(entry + k * exp_m * 60, 0)}" for k in range(1, mg + 1))
        return s
    if fmt == 2:
        s = f"📊 {disp} {'🟢' if up else '🔴'} {dw} ⏱ {exp_m} min | Entry {hm(entry, -3)} (UTC-3)"
        return s + (f"\nMG: up to {mg} steps" if mg else "")
    if fmt == 3:
        lines = [f"{disp} {'🔼' if up else '🔽'} {'COMPRA' if up else 'VENDA'} {exp_m}M", f"entrada {hm(entry, -3)} UTC-3"]
        lines += [f"gale {k} {hm(entry + k * exp_m * 60, -3)}" for k in range(1, mg + 1)]
        return "\n".join(lines)
    if fmt == 4:  # no timezone in message -> config default UTC+0
        s = f"PAIR: {disp}\nDIRECTION: {'BUY' if up else 'SELL'}\nTIME: {hm(entry, 0)}\nEXPIRY: M{exp_m}"
        return s + (f"\nMG: up to {mg} steps" if mg else "")
    sym = disp.replace("/", "")
    s = f"📋 LISTA M{exp_m} - UTC-3\nM{exp_m};{sym};{hm(entry, -3)};{d}"
    return s + (f"\n⚠️ Até {mg} gale" if mg else "")


def main():
    cfg = load_config()
    cfg["paths"]["db"] = os.path.join(BASE, "data", "synthetic.db")
    cfg["paths"]["events"] = os.path.join(BASE, "data", "synthetic_events.jsonl")
    for p in (cfg["paths"]["db"], cfg["paths"]["db"] + "-wal", cfg["paths"]["db"] + "-shm", cfg["paths"]["events"]):
        if os.path.exists(p):
            os.remove(p)
    con, ev = connect(cfg["paths"]["db"]), Events(cfg["paths"]["events"])
    now = int(time.time())
    t_lo, t_hi = now - 14 * 86400, now - 3600
    msgs = []   # (date, text, reply_to, kind)
    truth = []
    while len(truth) < 300:
        a = rng.choice(list(ASSETS))
        exp_m = rng.randint(1, 5)
        mg = rng.choices([0, 1, 2], [0.2, 0.5, 0.3])[0]
        entry = (rng.randint(t_lo, t_hi) // 60) * 60
        span = (mg + 1) * exp_m * 60
        if a in ("EURUSD", "GBPUSD", "XAUUSD") and not fx_ok(entry, span):
            continue
        d = rng.choice(["CALL", "PUT"])
        fmt = rng.randrange(6)
        disp = rng.choice(ASSETS[a])
        truth.append(dict(asset=a, dir=d, exp=exp_m * 60, entry=entry, mg=mg, fmt=fmt))
        msgs.append((entry - rng.randint(60, 300), render(fmt, disp, d, exp_m, entry, mg), None, "signal", len(truth) - 1))
    # 15 weekend OTC signals (broker-generated prices -> unverifiable)
    wk = [t for t in range(t_lo, t_hi, 3600) if time.gmtime(t).tm_wday >= 5]
    for i in range(15):
        entry = (rng.choice(wk) // 60) * 60 + 600
        d = rng.choice(["CALL", "PUT"])
        msgs.append((entry - 120, f"EUR/USD OTC | {'UP' if d == 'CALL' else 'DOWN'} | 2 min | {hm(entry, 0)} UTC", None, "otc", None))
    for i in range(5):
        msgs.append((rng.randint(t_lo, t_hi), rng.choice(["Good morning traders 🚀", "Register with my link for 50% bonus 💰💰",
                                                           "Next signal in 5 minutes, get ready!", "📢 VIP list tomorrow"]), None, "noise", None))
    for i in range(2):
        msgs.append((rng.randint(t_lo, t_hi), "📊 Today's results: 14 WIN ✅ 2 LOSS ❌ 🔥🔥", None, "summary", None))
    msgs.sort(key=lambda m: m[0])
    # assign message ids, then result posts (claims) after each real signal
    out = []
    for i, m in enumerate(msgs, start=1000):
        out.append((i,) + m)
    res = []
    rid = 100000
    for (mid, date, text, _, kind, ti) in out:
        if kind != "signal":
            continue
        t = truth[ti]
        last = t["entry"] + (t["mg"] + 1) * t["exp"]
        c = rng.choices(["WIN", "LOSS", "TIE"], [0.70, 0.25, 0.05])[0]
        disp = ASSETS[t["asset"]][0]
        if c == "WIN":
            k = rng.randint(0, t["mg"])
            txt = f"{disp} ✅ WIN" + (f" MG{k}" if k else " direct")
        elif c == "LOSS":
            txt = f"{disp} ❌ LOSS"
        else:
            txt = f"{disp} 🔄 DOJI refund"
        rid += 1
        res.append((rid, last + 30, txt, mid if rng.random() < 0.5 else None, "result", None))
    allm = sorted(out + res, key=lambda m: m[1])
    t0 = time.time()
    for (mid, date, text, reply, kind, _) in allm:
        pipeline.ingest(con, ev, cfg, "synthetic", mid, date, text, reply_to=reply)
    nsig = con.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    print(f"ingested {len(allm)} messages -> {nsig} signals in {time.time() - t0:.1f}s")
    # parser accuracy vs ground truth
    bad = 0
    for (mid, date, text, _, kind, ti) in out:
        if kind != "signal":
            continue
        t = truth[ti]
        s = con.execute("SELECT * FROM signals WHERE chat_id='synthetic' AND msg_id=?", (mid,)).fetchone()
        import json as _j
        exp_mg = [t["entry"] + k * t["exp"] for k in range(1, t["mg"] + 1)]
        if not s or (s["direction"], s["expiry_s"], s["entry_utc"], _j.loads(s["mg_entries"])) != (t["dir"], t["exp"], t["entry"], exp_mg) \
                or s["symbol"] != t["asset"]:
            bad += 1
            if bad <= 5:
                print("PARSE MISMATCH fmt", t["fmt"], repr(text), dict(s) if s else None, t)
    print(f"parser vs ground truth: {300 - bad}/300 exact")
    t0 = time.time()
    n = pipeline.check_due(con, ev, cfg, limit=1000)
    print(f"checked {n} signals in {time.time() - t0:.1f}s")
    # lookahead audit
    tr = con.execute("SELECT COUNT(*) n, SUM(entry_data_ms > entry_utc*1000) a, SUM(exit_data_ms > expiry_utc*1000) b,"
                     " MAX(exit_data_ms - expiry_utc*1000) mx FROM trades").fetchone()
    viol = sum(1 for a in prices.AUDIT if (a["req_end_ms"] or 0) > a["t"] * 1000 + 999 or (a["data_ms"] or 0) > a["t"] * 1000)
    print(f"LOOKAHEAD CHECK: {tr['n']} trades, entry-data-after-entry {tr['a']}, exit-data-after-expiry {tr['b']},"
          f" max(exit_data - expiry) = {tr['mx']} ms (must be <= 0); {len(prices.AUDIT)} price reads audited, violations {viol}")
    st = con.execute("SELECT s.source, t.precision, COUNT(*) n, AVG(t.expiry_utc*1000 - t.exit_data_ms) stale"
                     " FROM trades t JOIN signals s ON s.id=t.signal_id GROUP BY 1,2").fetchall()
    for r in st:
        print(f"precision {r['source']:7s} {r['precision']}: {r['n']} trades, mean exit staleness {r['stale'] / 1000:.2f}s")
    ledger.rebuild(con, ev, cfg)
    print()
    print(report.build(con, cfg, days=14))


if __name__ == "__main__":
    main()
