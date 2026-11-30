"""Paper (demo) ledger: simulated balance, never touches any broker.

Two variants rebuilt deterministically from the verified trades, in entry-time order:
  mg   : base stake, Martingale up to ledger.mg_max_steps following the channel's MG steps,
         each MG stake sized to recover all previous losses of the sequence + the base profit;
         daily stop after N fully lost sequences.
  nomg : base stake on the first entry only (optional daily loss stop).
Ties refund the stake (pnl 0) and end the sequence.
"""
import json

from .parser import _tz_offset_s


def mg_stakes(base, payout, steps):
    st = [base]
    for _ in range(steps):
        st.append((sum(st) + base * payout) / payout)
    return st


def day_key(ts, off):
    import time as _t
    return _t.strftime("%Y-%m-%d", _t.gmtime(ts + off))


def rebuild(con, ev, cfg):
    L = cfg["ledger"]
    p = float(L.get("payout", 0.85))
    start = float(L.get("start_balance", 1000))
    base = round(start * float(L.get("stake_pct", 1.0)) / 100, 2)
    cap = int(L.get("mg_max_steps", 1))
    stop_n = int(L.get("daily_stop_full_losses", 1))
    nomg_stop = int(L.get("nomg_daily_stop_losses", 0))
    off = _tz_offset_s(L.get("day_tz", "+00:00"), {}) or 0
    sigs = con.execute("SELECT * FROM signals WHERE status='checked' ORDER BY entry_utc, id").fetchall()
    con.execute("DELETE FROM ledger")
    bal = {"mg": start, "nomg": start}
    day_losses = {"mg": {}, "nomg": {}}
    rows = []
    for s in sigs:
        tr = {t["step"]: t for t in con.execute("SELECT * FROM trades WHERE signal_id=? ORDER BY step", (s["id"],))}
        if 0 not in tr:
            continue
        d = day_key(s["entry_utc"], off)
        # ---- no-MG ----
        if nomg_stop and day_losses["nomg"].get(d, 0) >= nomg_stop:
            rows.append(("nomg", s["id"], 0, d, s["entry_utc"], 0, "SKIP", 0, bal["nomg"], "daily stop"))
        elif bal["nomg"] < base:
            rows.append(("nomg", s["id"], 0, d, s["entry_utc"], 0, "SKIP", 0, bal["nomg"], "balance < stake"))
        else:
            o = tr[0]["outcome"]
            pnl = base * p if o == "WIN" else (-base if o == "LOSS" else 0.0)
            bal["nomg"] += pnl
            if o == "LOSS":
                day_losses["nomg"][d] = day_losses["nomg"].get(d, 0) + 1
            rows.append(("nomg", s["id"], 0, d, s["entry_utc"], base, o, pnl, bal["nomg"], ""))
        # ---- MG ----
        if stop_n and day_losses["mg"].get(d, 0) >= stop_n:
            rows.append(("mg", s["id"], 0, d, s["entry_utc"], 0, "SKIP", 0, bal["mg"], "daily stop"))
            continue
        allowed = min(cap, len(json.loads(s["mg_entries"] or "[]")))
        stakes = mg_stakes(base, p, allowed)
        for k in range(allowed + 1):
            if k not in tr:
                rows.append(("mg", s["id"], k, d, tr[k - 1]["expiry_utc"], 0, "SKIP", 0, bal["mg"], "no price data for MG step"))
                break
            stake = round(stakes[k], 2)
            if bal["mg"] < stake:
                rows.append(("mg", s["id"], k, d, tr[k]["entry_utc"], 0, "SKIP", 0, bal["mg"], "balance < stake"))
                break
            o = tr[k]["outcome"]
            pnl = stake * p if o == "WIN" else (-stake if o == "LOSS" else 0.0)
            bal["mg"] += pnl
            note = ""
            if o == "LOSS" and k == allowed:
                day_losses["mg"][d] = day_losses["mg"].get(d, 0) + 1
                note = "sequence lost"
            rows.append(("mg", s["id"], k, d, tr[k]["entry_utc"], stake, o, pnl, bal["mg"], note))
            if o != "LOSS":
                break
    con.executemany("INSERT INTO ledger(variant,signal_id,step,day,entry_utc,stake,outcome,pnl,balance,note)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    ev.emit("ledger_rebuilt", rows=len(rows), balance_mg=round(bal["mg"], 2), balance_nomg=round(bal["nomg"], 2))
    return bal
