"""Price access with a hard NO-LOOKAHEAD contract.

price_at(source, symbol, t) returns the last traded/quoted price with timestamp <= t (UTC seconds).
Every function only requests data whose window ENDS at t, and filters out anything later.
A module-level audit (AUDIT) records the latest timestamp ever requested/returned per call so tests
and the checker can assert that nothing after the decision time was read.

Precision:
  binance: aggTrades (ms timestamps)  -> '1s' ; fallback 1m kline close  -> '1m'
  mt5    : ticks (ms, bid by default) -> '1s' ; fallback last closed M1 bar close -> '1m'
"""
import fcntl
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

BINANCE = "https://api.binance.com"
_sess = requests.Session()
CFG = {}
AUDIT = []          # list of dicts: {"t": decision_t, "req_end_ms": .., "data_ms": ..}
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def configure(cfg):
    CFG.clear()
    CFG.update(cfg or {})


def _audit(t, req_end_ms, data_ms):
    AUDIT.append({"t": t, "req_end_ms": req_end_ms, "data_ms": data_ms})
    if req_end_ms is not None and req_end_ms > t * 1000 + 999:
        raise AssertionError(f"lookahead: requested data up to {req_end_ms} for t={t}")
    if data_ms is not None and data_ms > t * 1000:
        raise AssertionError(f"lookahead: used data at {data_ms} for t={t}")


def _get(path, params, tries=4):
    for i in range(tries):
        try:
            r = _sess.get(BINANCE + path, params=params, timeout=15)
            if r.status_code in (418, 429):
                time.sleep(int(r.headers.get("Retry-After", 5)))
                continue
            r.raise_for_status()
            time.sleep(float(CFG.get("binance_sleep_s", 0.05)))
            return r.json()
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(1 + 2 * i)


def binance_klines(symbol, start_ms, end_ms, interval="1m"):
    return _get("/api/v3/klines", {"symbol": symbol, "interval": interval, "startTime": start_ms,
                                   "endTime": end_ms, "limit": 1000})


def binance_price_at(symbol, t):
    """Last aggTrade with T <= t*1000. Windows grow 2s->10s->60s; shrink if a window is full."""
    end = t * 1000
    for win in (2, 10, 60):
        start = end - win * 1000
        rows = _get("/api/v3/aggTrades", {"symbol": symbol, "startTime": start, "endTime": end, "limit": 1000})
        if len(rows) == 1000:   # window saturated: last rows may be missing, narrow to the final 500ms
            rows = _get("/api/v3/aggTrades", {"symbol": symbol, "startTime": end - 500, "endTime": end, "limit": 1000})
        rows = [r for r in rows if int(r["T"]) <= end]
        if rows:
            last = max(rows, key=lambda r: (int(r["T"]), int(r["a"])))
            _audit(t, end, int(last["T"]))
            return {"price": float(last["p"]), "data_ms": int(last["T"]), "precision": "1s"}
    # fallback: close of the last fully closed 1m candle (close time <= t)
    kl = binance_klines(symbol, end - 5 * 60_000, end - 1)
    kl = [k for k in kl if int(k[6]) <= end]
    if kl:
        k = kl[-1]
        _audit(t, end - 1, int(k[6]))
        return {"price": float(k[4]), "data_ms": int(k[6]), "precision": "1m"}
    return None


# ---------------- MT5 (Wine, read-only) -----------------
def mt5_offset(utc_ts):
    """Server time = UTC + offset. IC Markets uses New York time + 7h (GMT+2 winter / GMT+3 summer)."""
    o = CFG.get("mt5_server_offset", "auto")
    if o not in (None, "auto"):
        return int(float(o) * 3600)
    ny = datetime.fromtimestamp(utc_ts, tz=timezone.utc).astimezone(ZoneInfo("America/New_York"))
    return int(ny.utcoffset().total_seconds()) + 7 * 3600


def mt5_call(req):
    """Run mt5_fetch.py under Wine with a file lock (one invocation at a time)."""
    py = CFG.get("mt5_python", "/root/.mt5-icmarkets/drive_c/Python310/python.exe")
    env = dict(os.environ, DISPLAY=CFG.get("mt5_display", ":101"),
               WINEPREFIX=CFG.get("mt5_prefix", "/root/.mt5-icmarkets"), WINEDEBUG="-all")
    tmpdir = os.path.join(BASE, "data", "tmp")
    os.makedirs(tmpdir, exist_ok=True)
    with open(os.path.join(tmpdir, "mt5.lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        fi = tempfile.NamedTemporaryFile("w", dir=tmpdir, suffix=".json", delete=False)
        json.dump(req, fi); fi.close()
        fo = fi.name + ".out"
        winp = lambda p: "Z:" + p.replace("/", "\\")
        try:
            subprocess.run(["nice", "-n", "10", "wine", py, winp(os.path.join(BASE, "mt5_fetch.py")),
                            winp(fi.name), winp(fo)], env=env, timeout=600,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            out = json.load(open(fo))
        finally:
            for p in (fi.name, fo):
                try:
                    os.remove(p)
                except OSError:
                    pass
    if not out.get("ok"):
        raise RuntimeError("mt5_fetch failed: %s" % out.get("error"))
    return out


def mt5_prices_at(points):
    """points: [(symbol, utc_t)] -> list of {price, data_ms (UTC), precision} | None. One Wine call."""
    if not points:
        return []
    lb = int(CFG.get("tick_lookback_s", 180))
    req = {"points": [{"symbol": s, "t": t + mt5_offset(t), "lookback": lb} for s, t in points]}
    out = mt5_call(req)
    res = []
    use_mid = CFG.get("mt5_price", "bid") == "mid"
    for (sym, t), r in zip(points, out["results"]):
        off = mt5_offset(t)
        if r.get("tick"):
            tm, bid, ask = r["tick"]
            data_ms = tm - off * 1000
            _audit(t, t * 1000, data_ms)   # request window ends at t
            res.append({"price": (bid + ask) / 2 if use_mid and ask else bid, "data_ms": data_ms, "precision": "1s"})
        elif r.get("m1"):
            bt, o, c = r["m1"]
            data_ms = (bt + 60 - off) * 1000
            _audit(t, t * 1000, data_ms)
            res.append({"price": c, "data_ms": data_ms, "precision": "1m"})
        else:
            res.append(None)
    return res
