"""Text report: per-day + to-date stats, Wilson CI, claimed vs verified, paper P&L, verdict."""
import json
import math
from collections import Counter, defaultdict

from .ledger import day_key
from .parser import _tz_offset_s


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    ph = k / n
    d = 1 + z * z / n
    c = ph + z * z / (2 * n)
    a = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n))
    return ((c - a) / d, (c + a) / d)


def pct(x):
    return f"{100 * x:.1f}%"


def longest_run(seq, val="LOSS"):
    best = cur = 0
    for v in seq:
        if v == val:
            cur += 1
            best = max(best, cur)
        elif v != "TIE":
            cur = 0
    return best


def _block(sigs, trades, ledger, cfg, title):
    p = float(cfg["ledger"]["payout"])
    be = 1 / (1 + p)
    L = []
    st = Counter(s["status"] for s in sigs)
    src = Counter(s["source"] for s in sigs if s["status"] == "unverifiable")
    checked = [s for s in sigs if s["status"] == "checked"]
    w = sum(t["outcome"] == "WIN" for t in trades)
    l = sum(t["outcome"] == "LOSS" for t in trades)
    ti = sum(t["outcome"] == "TIE" for t in trades)
    n = w + l
    lo, hi = wilson(w, n)
    t0 = [t for t in trades if t["step"] == 0]
    w0 = sum(t["outcome"] == "WIN" for t in t0)
    n0 = sum(t["outcome"] in ("WIN", "LOSS") for t in t0)
    seq = Counter((s["verified"], s["verified_step"]) for s in checked)
    seq_w = sum(v for (o, _), v in seq.items() if o == "WIN")
    seq_l = sum(v for (o, _), v in seq.items() if o == "LOSS")
    L.append(f"== {title} ==")
    L.append(f"signals {len(sigs)} | verifiable checked {len(checked)} | unverifiable {st.get('unverifiable', 0)}"
             f" (OTC {src.get('otc', 0)}, unsupported {src.get('unsupported', 0)}) | no data {st.get('no_data', 0)}"
             f" | pending {st.get('pending', 0)}")
    L.append(f"per-trade (all steps): {w}W/{l}L/{ti}T  win rate {pct(w / n) if n else 'n/a'}"
             f"  Wilson95 [{pct(lo)}, {pct(hi)}]  (break-even {pct(be)})")
    if n0:
        a0, b0 = wilson(w0, n0)
        L.append(f"first entry only: {w0}/{n0} = {pct(w0 / n0)}  Wilson95 [{pct(a0)}, {pct(b0)}]")
    steps = " ".join(f"step{k}:{v}" for (o, k), v in sorted(seq.items(), key=lambda x: (x[0][0] or '', x[0][1] or 0)) if o == "WIN")
    L.append(f"sequences (channel MG steps): won {seq_w} ({steps}) | lost {seq_l} | ties {sum(v for (o, _), v in seq.items() if o == 'TIE')}")
    tr_sorted = sorted(trades, key=lambda t: (t["entry_utc"], t["step"]))
    seq_sorted = [s["verified"] for s in sorted(checked, key=lambda s: s["entry_utc"])]
    L.append(f"longest losing run: {longest_run([t['outcome'] for t in tr_sorted])} trades,"
             f" {longest_run(seq_sorted)} sequences")
    claimed = [s for s in checked if s["claimed"]]
    if claimed:
        cw = sum(s["claimed"] == "WIN" for s in claimed)
        vw = sum(s["verified"] == "WIN" for s in claimed)
        mm = sum(1 for s in claimed if s["mismatch"])
        kinds = Counter(f"claimed {s['claimed']}{'' if s['claimed_step'] in (None, 0) else s['claimed_step']}"
                        f"->real {s['verified']}{'' if not s['verified_step'] else s['verified_step']}"
                        for s in claimed if s["mismatch"])
        L.append(f"channel claimed sequence win rate {pct(cw / len(claimed))} vs verified {pct(vw / len(claimed))}"
                 f" on {len(claimed)} signals with a result post | mismatches {mm} ({pct(mm / len(claimed))})")
        if kinds:
            L.append("  mismatch types: " + ", ".join(f"{k} x{v}" for k, v in kinds.most_common(6)))
    else:
        L.append("channel claims: none attached")
    prec = Counter(t["precision"] for t in trades)
    L.append(f"precision: 1s {prec.get('1s', 0)} trades, 1m (low precision) {prec.get('1m', 0)}")
    flags = Counter(f for s in sigs for f in json.loads(s["flags"] or "[]"))
    if flags:
        L.append("flags: " + ", ".join(f"{k} {v}" for k, v in flags.items()))
    for var, label in (("nomg", "no-Martingale"), ("mg", f"Martingale cap {cfg['ledger']['mg_max_steps']}")):
        rows = [r for r in ledger if r["variant"] == var]
        live = [r for r in rows if r["outcome"] != "SKIP"]
        pnl = sum(r["pnl"] for r in live)
        stake = sum(r["stake"] for r in live)
        skips = sum(1 for r in rows if r["outcome"] == "SKIP")
        bal = rows[-1]["balance"] if rows else None
        L.append(f"paper {label}: {len(live)} trades, staked ${stake:,.2f}, P&L ${pnl:+,.2f}"
                 + (f", balance ${bal:,.2f}" if bal is not None else "") + (f", skipped {skips}" if skips else ""))
    return L, (w, n, lo, hi, len(checked))


def build(con, cfg, days=None, chat_id=None, label=None):
    """Full report; chat_id limits it to one channel (signals, verified trades, ledger rows, messages)."""
    off = _tz_offset_s(cfg["ledger"].get("day_tz", "+00:00"), {}) or 0
    where, args = ("WHERE chat_id=?", (str(chat_id),)) if chat_id is not None else ("", ())
    sigs = [dict(r) for r in con.execute(f"SELECT * FROM signals {where} ORDER BY entry_utc", args)]
    by_sig = {s["id"]: s for s in sigs}
    trades = [dict(r) for r in con.execute("SELECT * FROM trades ORDER BY entry_utc, step") if r["signal_id"] in by_sig]
    ledger = [dict(r) for r in con.execute("SELECT * FROM ledger ORDER BY id") if r["signal_id"] in by_sig]
    msgs = Counter(r["kind"] for r in con.execute(f"SELECT kind FROM messages {where}", args))
    out = ["BINARY SIGNALS - PAPER TEST (no real money, no broker orders)"
           + (f" - channel {label or chat_id}" if chat_id is not None else "")]
    out.append("messages: " + ", ".join(f"{k} {v}" for k, v in sorted(msgs.items())))
    per_day_s, per_day_t, per_day_l = defaultdict(list), defaultdict(list), defaultdict(list)
    for s in sigs:
        per_day_s[day_key(s["entry_utc"], off)].append(s)
    for t in trades:
        per_day_t[day_key(by_sig[t["signal_id"]]["entry_utc"], off)].append(t)
    for r in ledger:
        per_day_l[r["day"]].append(r)
    dlist = sorted(per_day_s)
    if days:
        dlist = dlist[-days:]
    out.append("")
    out.append("per day: date | signals | checked | unverif | W/L/T | win% | P&L noMG | P&L MG")
    for d in dlist:
        ts = per_day_t[d]
        w = sum(t["outcome"] == "WIN" for t in ts); l = sum(t["outcome"] == "LOSS" for t in ts)
        ti = sum(t["outcome"] == "TIE" for t in ts)
        pn = sum(r["pnl"] for r in per_day_l[d] if r["variant"] == "nomg")
        pm = sum(r["pnl"] for r in per_day_l[d] if r["variant"] == "mg")
        stop = " (MG daily stop)" if any(r["note"] == "daily stop" and r["variant"] == "mg" for r in per_day_l[d]) else ""
        out.append(f"{d} | {len(per_day_s[d])} | {sum(s['status'] == 'checked' for s in per_day_s[d])} |"
                   f" {sum(s['status'] == 'unverifiable' for s in per_day_s[d])} | {w}/{l}/{ti} |"
                   f" {pct(w / (w + l)) if w + l else 'n/a'} | {pn:+.2f} | {pm:+.2f}{stop}")
    out.append("")
    blk, (w, n, lo, hi, nsig) = _block(sigs, trades, ledger, cfg, "TO DATE")
    out += blk
    p = float(cfg["ledger"]["payout"])
    be = 1 / (1 + p)
    need = int(cfg["report"].get("min_signals_for_verdict", 100))
    if nsig < need:
        v = f"VERDICT: not enough data ({nsig}/{need} verifiable signals) - no conclusion yet."
    elif lo > be:
        v = f"VERDICT: win rate {pct(w / n)} is ABOVE break-even {pct(be)} with 95% confidence (lower bound {pct(lo)})."
    elif hi < be:
        v = f"VERDICT: NO EDGE - win rate {pct(w / n)} is BELOW break-even {pct(be)} with 95% confidence (upper bound {pct(hi)})."
    else:
        v = f"VERDICT: INCONCLUSIVE - interval [{pct(lo)}, {pct(hi)}] contains break-even {pct(be)}; keep paper-testing."
    out.append(v)
    out.append("Note: Martingale does not change break-even; it only reshapes risk (rare large losses).")
    return "\n".join(out)
