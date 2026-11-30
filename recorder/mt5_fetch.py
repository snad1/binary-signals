"""READ-ONLY MT5 price helper. Runs under Wine Windows-Python (MetaTrader5 package).

Never places orders, never calls order_* functions, never restarts the terminal.
mt5.shutdown() only closes THIS process's IPC link; the shared terminal keeps running.

Usage (from Linux):
  wine /root/.mt5-icmarkets/drive_c/Python310/python.exe Z:\\opt\\binary-signals\\mt5_fetch.py IN.json OUT.json
IN.json:  {"points": [{"symbol": "EURUSD", "t": <server-time epoch seconds>, "lookback": 180}, ...],
           "probe": true|false}
OUT.json: {"ok": bool, "error": str|null, "results": [{"tick": [time_msc, bid, ask] | null,
           "m1": [bar_time, open, close] | null}, ...], "probe": {...}}
Each point returns the LAST tick with time <= t (never later) and the last COMPLETED M1 bar
ending <= t, i.e. no data from after t is ever returned.
"""
import json
import sys

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"


def main():
    inp, outp = sys.argv[1], sys.argv[2]
    req = json.load(open(inp))
    out = {"ok": False, "error": None, "results": [], "probe": None}
    try:
        import MetaTrader5 as mt5
        if not mt5.initialize(path=TERMINAL, timeout=60000):
            out["error"] = "initialize failed %s" % (mt5.last_error(),)
            json.dump(out, open(outp, "w"))
            return
        try:
            if req.get("probe"):
                p = {}
                for s in ("EURUSD", "GBPUSD", "XAUUSD"):
                    t = mt5.symbol_info_tick(s)
                    p[s] = None if t is None else [int(t.time), float(t.bid), float(t.ask)]
                out["probe"] = p
            selected = set()
            for pt in req.get("points", []):
                sym, t = pt["symbol"], int(pt["t"])
                lb = int(pt.get("lookback", 180))
                if sym not in selected:
                    mt5.symbol_select(sym, True)
                    selected.add(sym)
                res = {"tick": None, "m1": None}
                ticks = mt5.copy_ticks_range(sym, t - lb, t, mt5.COPY_TICKS_ALL)
                if ticks is not None and len(ticks):
                    best = None
                    for tk in ticks:
                        tm = int(tk["time_msc"])
                        if tm <= t * 1000 and float(tk["bid"]) > 0:
                            if best is None or tm >= best[0]:
                                best = (tm, float(tk["bid"]), float(tk["ask"]))
                    if best:
                        res["tick"] = list(best)
                # M1 bars whose CLOSE (open+60) <= t
                bars = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, t - 60 - lb, t)
                if bars is not None and len(bars):
                    ok = [b for b in bars if int(b["time"]) + 60 <= t]
                    if ok:
                        b = ok[-1]
                        res["m1"] = [int(b["time"]), float(b["open"]), float(b["close"])]
                out["results"].append(res)
            # optional raw M1 ranges (diagnostics, e.g. server-time offset check)
            out["bars"] = []
            for br in req.get("bars", []):
                mt5.symbol_select(br["symbol"], True)
                bars = mt5.copy_rates_range(br["symbol"], mt5.TIMEFRAME_M1, int(br["from"]), int(br["to"]))
                out["bars"].append([] if bars is None else
                                   [[int(b["time"]), float(b["close"])] for b in bars])
            out["ok"] = True
        finally:
            mt5.shutdown()
    except Exception as e:  # noqa
        out["error"] = repr(e)
    json.dump(out, open(outp, "w"))


if __name__ == "__main__":
    main()
