"""Diagnostic: verify the MT5 server-time offset by correlating MT5 EURUSD M1 returns
with Binance EURUSDT 1m returns over a range of hour shifts. Read-only."""
import json, sys, time, calendar
sys.path.insert(0, "/opt/binary-signals")
from bs import prices

def main(day=None):
    # pick a recent weekday window 08:00-16:00 UTC
    t = int(time.time()) - 86400
    while time.gmtime(t).tm_wday >= 5:
        t -= 86400
    g = time.gmtime(t)
    start = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 8, 0, 0))
    end = start + 8 * 3600
    # MT5 bars in server time, wide (+-5h) to test shifts
    res = prices.mt5_call({"bars": [{"symbol": "EURUSD", "from": start - 5 * 3600, "to": end + 5 * 3600}]})
    mt = {b[0]: b[1] for b in res["bars"][0]}
    bn = {}
    s = start
    while s < end:
        kl = prices.binance_klines("EURUSDT", s * 1000, min(end, s + 1000 * 60) * 1000 - 1)
        for k in kl:
            bn[k[0] // 1000] = float(k[4])
        s += 1000 * 60
    best = None
    for h in range(-4, 5):
        xs, ys = [], []
        for ts in sorted(bn):
            a0, a1 = mt.get(ts + h * 3600 - 60), mt.get(ts + h * 3600)
            b0, b1 = bn.get(ts - 60), bn.get(ts)
            if None not in (a0, a1, b0, b1):
                xs.append(a1 - a0); ys.append(b1 - b0)
        if len(xs) < 50:
            print(h, "n/a"); continue
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        vx = sum((x - mx) ** 2 for x in xs) ** .5; vy = sum((y - my) ** 2 for y in ys) ** .5
        c = cov / (vx * vy) if vx and vy else 0
        print(f"shift {h:+d}h corr={c:.3f} n={len(xs)}")
        if best is None or c > best[1]:
            best = (h, c)
    print("best offset (server = UTC + h):", best, "| rule-based offset now:",
          prices.mt5_offset(start + 4 * 3600) / 3600)

if __name__ == "__main__":
    main()
