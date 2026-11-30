#!/usr/bin/env python3
"""Deriv DEMO test-bot report. Usage: report.py [--short] [--db PATH]"""
import argparse, os, sqlite3, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dd import mg, mapping

DB = "/opt/deriv-demo/data/deriv_demo.db"
SIGNALS_DB = "/opt/binary-signals/data/signals.db"


def arm_stats(con, arm):
    seqs = [dict(r) for r in con.execute(
        "SELECT * FROM sequences WHERE arm=? ORDER BY start_utc, id", (arm,))]
    trades = [dict(r) for r in con.execute(
        "SELECT * FROM trades WHERE arm=? AND result IN ('won','lost') ORDER BY buy_utc, id", (arm,))]
    fin = [s for s in seqs if s["status"] in ("won", "full_loss")]
    lv = collections.Counter(s["won_level"] for s in fin if s["status"] == "won")
    n = len(trades)
    k = sum(t["result"] == "won" for t in trades)
    ratios = [t["ratio"] for t in trades if t["ratio"]]
    ratio = sum(ratios) / len(ratios) if ratios else None
    # equity curve with stakes deducted at buy, credited at settle (=> real bankroll need)
    ev = []
    for t in trades:
        ev.append((t["buy_utc"] or 0, 0, -t["stake"]))
        ev.append((t["exit_utc"] or t["expiry_utc"] or t["buy_utc"] or 0, 1, t["stake"] + (t["profit"] or 0)))
    eq = peak = dd = 0.0
    for _, _, x in sorted(ev):
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    run = best = 0
    for t in trades:
        run = run + 1 if t["result"] == "lost" else 0
        best = max(best, run)
    outlay = {}
    for t in trades:
        outlay[t["seq_id"]] = outlay.get(t["seq_id"], 0) + t["stake"]
    return dict(seqs=seqs, fin=fin, lv=lv, n=n, k=k, ratio=ratio,
                pnl=round(sum(t["profit"] or 0 for t in trades), 2), dd=round(dd, 2),
                max_outlay=round(max(outlay.values()), 2) if outlay else 0.0, lose_run=best,
                status=collections.Counter(s["status"] for s in seqs),
                last_bal=trades[-1]["balance_after"] if trades else None)


def fmt_arm(name, st, short=False):
    L = [f"[{name}] sequences finished {len(st['fin'])}"
         + (f" (other: {dict((k, v) for k, v in st['status'].items() if k not in ('won', 'full_loss'))})"
            if set(st['status']) - {'won', 'full_loss'} else "")]
    if st["fin"]:
        L.append("  won at level 0..7: " + " ".join(f"{i}:{st['lv'].get(i, 0)}" for i in range(8))
                 + f" | full losses: {sum(1 for s in st['fin'] if s['status'] == 'full_loss')}")
    if st["n"]:
        p, lo, hi = mg.wilson(st["k"], st["n"])
        be = mg.break_even(st["ratio"]) if st["ratio"] else None
        verdict = ""
        if be is not None:
            verdict = " -> above break-even" if lo > be else (" -> BELOW break-even" if hi < be else " -> not distinguishable")
        L.append(f"  trades {st['n']}: win {st['k']}/{st['n']} = {p:.1%} (95% {lo:.1%}-{hi:.1%})"
                 + (f" vs break-even {be:.1%} @payout x{st['ratio']:.3f}{verdict}" if be else ""))
        L.append(f"  net P&L ${st['pnl']:+.2f} | max drawdown ${st['dd']:.2f} | bankroll needed "
                 f"${max(st['dd'], st['max_outlay']):.2f} (max seq outlay ${st['max_outlay']:.2f}"
                 + (f", full 8-level ladder ${sum(mg.ladder(1, st['ratio'])):.2f}" if st['ratio'] else "")
                 + f") | longest losing run {st['lose_run']} trades")
    return L


def mirror_extra(con):
    c = collections.Counter(r[0] for r in con.execute("SELECT status FROM mirror_signals"))
    L = ["  signals seen: " + (", ".join(f"{k} {v}" for k, v in sorted(c.items())) or "none")
         + f" | no Deriv equivalent: {c.get('no_equivalent', 0)}"]
    durs = sorted({r[0] for r in con.execute("SELECT DISTINCT duration_s FROM sequences WHERE arm='mirror'")})
    if durs:
        L.append(f"  durations used: {', '.join(f'{d // 60}m' for d in durs if d)}")
    try:
        s = sqlite3.connect(f"file:{SIGNALS_DB}?mode=ro", uri=True)
        rows = {(a, d, e) for a, d, e in s.execute("SELECT COALESCE(asset_raw,asset), direction, entry_utc FROM signals")}
        m = sum(1 for a, _, _ in rows if mapping.to_deriv(a))
        L.append(f"  recorder history (all channels): {len(rows)} unique signals, {m} map to a Deriv FX pair, "
                 f"{len(rows) - m} no equivalent")
    except Exception:
        pass
    return L


DEFAULT_CAP = 3


def _end(t):
    return t["exit_utc"] or t["expiry_utc"] or ((t["buy_utc"] or 0) + (t["duration_s"] or 0))


def peak_at_risk(con, arms=("mirror", "control"), now=None):
    """Peak demo money tied up at once across overlapping Martingale ladders.
    A sequence's stakes stay 'at risk' from each buy until the sequence ends (a later win recovers them),
    so at time t at-risk = sum over running sequences of everything staked so far.
    worst = the same peak if every running sequence went on to its full ladder (committed exposure)."""
    import time as _t
    now = now or int(_t.time())
    q = ",".join("?" * len(arms))
    trades = [dict(r) for r in con.execute(
        f"SELECT t.*, s.max_level AS smax, s.status AS sstatus FROM trades t JOIN sequences s ON s.id=t.seq_id "
        f"WHERE t.arm IN ({q}) AND t.buy_utc IS NOT NULL ORDER BY t.buy_utc", arms)]
    by_seq = collections.defaultdict(list)
    for t in trades:
        by_seq[t["seq_id"]].append(t)
    ev = []
    for sid, ts in by_seq.items():
        done = ts[-1]["result"] in ("won", "lost") and (ts[-1]["result"] == "won" or ts[-1]["sstatus"] != "running")
        end = max(_end(t) for t in ts) if done else now
        ratio = next((t["ratio"] for t in ts if t["ratio"]), 0.88)
        ladder = sum(mg.ladder(ts[0]["stake"] or 1.0, ratio, ts[0]["smax"] if ts[0]["smax"] is not None else mg.MAX_LEVEL))
        start = ts[0]["buy_utc"]
        for t in ts:
            ev.append((t["buy_utc"], 1, t["stake"] or 0, 0))
        ev.append((start, 1, 0, ladder))
        ev.append((end, 0, -sum(t["stake"] or 0 for t in ts), -ladder))
    cur = worst = conc = 0.0
    peak = peak_w = peak_c = 0.0
    when = None
    for tm, _, x, w in sorted(ev, key=lambda e: (e[0], e[1])):
        cur += x
        worst += w
        conc += (1 if w > 0 else -1 if w < 0 else 0)
        if cur > peak:
            peak, when = cur, tm
        peak_w = max(peak_w, worst)
        peak_c = max(peak_c, conc)
    return {"peak": round(peak, 2), "at": when, "worst": round(peak_w, 2), "concurrent": int(peak_c)}


def capped_tally(seqs, trades_by_seq, default_cap=DEFAULT_CAP):
    """What each finished mirror sequence would have done if capped at its channel's own max level."""
    n = w = 0
    pnl_cap = pnl_act = 0.0
    for s in seqs:
        if s["status"] not in ("won", "full_loss"):
            continue
        cap = s.get("channel_max_mg")
        cap = default_cap if cap is None else int(cap)
        ts = sorted(trades_by_seq.get(s["id"], []), key=lambda t: t["level"])
        n += 1
        pnl_act += s["pnl"] or 0.0
        if s["status"] == "won" and s["won_level"] is not None and s["won_level"] <= cap:
            w += 1
            pnl_cap += s["pnl"] or 0.0
        else:
            pnl_cap += sum(t["profit"] or 0.0 for t in ts if t["level"] <= cap)
    return {"n": n, "won": w, "pnl_cap": round(pnl_cap, 2), "pnl_act": round(pnl_act, 2)}


def per_channel(con, short=False):
    """One line per channel for the mirror arm: signals seen by status, sequences, levels, P&L, capped tally."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(mirror_signals)")}
    if "channel" not in cols:
        return []
    sig = collections.defaultdict(collections.Counter)
    for ch, st in con.execute("SELECT COALESCE(channel,'(untagged)'), status FROM mirror_signals"):
        sig[ch][st] += 1
    seqs = [dict(r) for r in con.execute("SELECT * FROM sequences WHERE arm='mirror' ORDER BY id")]
    tb = collections.defaultdict(list)
    for t in con.execute("SELECT seq_id, level, profit, stake, result FROM trades WHERE arm='mirror'"):
        tb[t[0]].append(dict(t))
    by_ch = collections.defaultdict(list)
    for q in seqs:
        by_ch[q["channel"] or "(untagged)"].append(q)
    L = ["  per channel:"]
    for ch in sorted(set(sig) | set(by_ch)):
        c = sig.get(ch, collections.Counter())
        qs = by_ch.get(ch, [])
        fin = [q for q in qs if q["status"] in ("won", "full_loss")]
        lv = collections.Counter(q["won_level"] for q in fin if q["status"] == "won")
        fl = sum(1 for q in fin if q["status"] == "full_loss")
        ct = capped_tally(qs, tb)
        cap = next((q["channel_max_mg"] for q in qs if q["channel_max_mg"] is not None), None)
        seen = sum(c.values())
        traded = c.get("started", 0) + c.get("scheduled", 0)
        line = (f"  • {ch}: signals {seen} (traded {traded}, late {c.get('late', 0)}, no Deriv pair "
                f"{c.get('no_equivalent', 0)}, closed {c.get('market_closed', 0)})")
        if fin:
            line += (f" | seq {len(fin)}: lv " + " ".join(f"{i}:{lv.get(i, 0)}" for i in range(8) if lv.get(i, 0))
                     + f" full-loss {fl} P&L ${sum(q['pnl'] or 0 for q in fin):+.2f}"
                     + f" | capped at L{cap if cap is not None else DEFAULT_CAP}: {ct['won']}/{ct['n']} won, P&L ${ct['pnl_cap']:+.2f}")
        L.append(line)
    return L


def risk_lines(con):
    L = []
    for arms, name in ((("mirror",), "mirror"), (("mirror", "control"), "mirror+control")):
        r = peak_at_risk(con, arms)
        if r["peak"]:
            L.append(f"  peak demo money at risk at once ({name}): ${r['peak']:.2f}, {r['concurrent']} ladders overlapping;"
                     f" if all had run to level 7: ${r['worst']:.2f}")
    return L


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB)
    ap.add_argument("--short", action="store_true")
    a = ap.parse_args()
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    out = ["Deriv DEMO test bot (real broker-settled demo trades, $1 base, MG up to 7 levels)"]
    sts = {}
    for arm, label in (("mirror", "1 MIRROR channel signals on real FX"),
                       ("control", "2 CONTROL random R_75 5m"), ("smoke", "smoke test")):
        st = arm_stats(con, arm)
        sts[arm] = st
        if arm == "smoke" and not st["seqs"]:
            continue
        out += fmt_arm(label, st)
        if arm == "mirror":
            out += mirror_extra(con)
            out += per_channel(con, a.short)
            out += risk_lines(con)
    bal = con.execute("SELECT balance_after FROM trades WHERE balance_after IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if bal:
        out.append(f"Demo balance ${bal[0]:,.2f}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
