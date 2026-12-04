"""Stats for the Pocket Option DEMO bot.

    python -m po_demo.report            # full, with a per-level table
    python -m po_demo.report --compact  # 07:00 report section in plain words, under ~1,500 chars
"""
import argparse
import collections
import os
import pathlib
import sqlite3
import statistics
import time

from . import mg
from .config import Settings

FINISHED = ("won", "full_loss")
# Ladders the user ended from the Live page: never counted as a full loss, shown with the other early stops.
USER_STOPPED = ("cancelled_by_user", "stopped_by_user")
STOPPED = ("aborted", "interrupted", "missed_restart", *USER_STOPPED)
COMPACT_LIMIT = 1500


def _rows(con, sql):
    return [dict(r) for r in con.execute(sql)]


def load(path):
    """(ladders, orders, signals) as lists of dicts, read-only."""
    con = sqlite3.connect(pathlib.Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        return (_rows(con, "SELECT * FROM ladders ORDER BY id"), _rows(con, "SELECT * FROM orders ORDER BY id"),
                _rows(con, "SELECT * FROM signals_seen ORDER BY signal_id"))
    finally:
        con.close()


def max_drawdown(orders):
    """Largest peak-to-trough drop of cumulative P&L over settled orders, in close order."""
    eq = peak = dd = 0.0
    for o in sorted(orders, key=lambda o: (o["close_utc"] or o["open_utc"] or 0, o["id"])):
        eq += o["pnl"] or 0.0
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return round(dd, 2)


def peak_at_risk(ladders, orders, now=None):
    """Most demo money tied up at once: a ladder's stakes stay at risk from each order until the ladder ends."""
    now = now or time.time()
    by = collections.defaultdict(list)
    for o in orders:
        if o["open_utc"] is not None:
            by[o["ladder_id"]].append(o)
    lad = {x["id"]: x for x in ladders}
    ev = []
    for lid, os_ in by.items():
        total = 0.0
        for o in os_:
            ev.append((o["open_utc"], 1, o["stake"] or 0.0))
            total += o["stake"] or 0.0
        ends = [o["close_utc"] for o in os_ if o["close_utc"]]
        ended = (lad.get(lid) or {}).get("ended_utc")
        # never release before the ladder's last order closed, whichever timestamp is later
        end = max([x for x in ends + [ended] if x] or [now])
        ev.append((end, 0, -total))
    cur = peak = 0.0
    for _, _, x in sorted(ev):
        cur += x
        peak = max(peak, cur)
    return round(peak, 2)


def group_stats(ladders, orders, signals, now=None):
    """Numbers for one channel (or all): ladders, levels, first-entry win rate, P&L, risk, counts."""
    fin = [x for x in ladders if x["status"] in FINISHED]
    won_at = collections.Counter(x["final_level"] for x in fin if x["status"] == "won")
    settled = [o for o in orders if o["result"] in ("win", "loss", "tie")]
    per_level = collections.defaultdict(collections.Counter)
    for o in settled:
        per_level[o["level"]][o["result"]] += 1
    l0 = [o for o in settled if o["level"] == 0 and o["result"] in ("win", "loss")]
    pcts = [o["payout_pct"] for o in l0 if o["payout_pct"]]
    offsets = [x["aligned_entry_utc"] - x["channel_entry_utc"] for x in ladders
               if x["aligned_entry_utc"] is not None and x["channel_entry_utc"] is not None]
    return {
        "ladders": len(ladders), "finished": len(fin), "won_at": won_at,
        "full_loss": sum(1 for x in fin if x["status"] == "full_loss"),
        "per_level": per_level,
        "l0_k": sum(1 for o in l0 if o["result"] == "win"), "l0_n": len(l0),
        "ratio": (statistics.mean(pcts) / 100.0) if pcts else None,
        "pnl": round(sum(x["pnl"] or 0.0 for x in ladders), 2),
        "dd": max_drawdown(settled), "risk": peak_at_risk(ladders, orders, now),
        "lad_status": collections.Counter(x["status"] for x in ladders),
        "sig_status": collections.Counter(s["status"] for s in signals),
        "signals": len(signals),
        "offset_med_min": (statistics.median(offsets) / 60.0) if offsets else None,
        "after_channel": sum(1 for d in offsets if d > 0), "n_offsets": len(offsets),
    }


def _l0_text(st):
    if not st["l0_n"]:
        return "L0 n/a"
    p, lo, hi = mg.wilson(st["l0_k"], st["l0_n"])
    txt = f"L0 {st['l0_k']}/{st['l0_n']} {p:.0%} [{lo:.0%}-{hi:.0%}]"
    if st["ratio"]:
        be = mg.break_even(st["ratio"])
        verdict = "above" if lo > be else ("below" if hi < be else "n.s.")
        txt += f" vs BE {be:.0%} {verdict}"
    return txt


def _won_text(st):
    return " ".join(f"{lv}:{n}" for lv, n in sorted(st["won_at"].items()) if lv is not None) or "-"


def _counts_text(st):
    ls = st["lad_status"]
    aborted = ls.get("aborted", 0) + ls.get("missed_restart", 0)
    txt = (f"sig {st['signals']} late {st['sig_status'].get('late', 0)} noeq {st['sig_status'].get('no_equivalent', 0)} "
           f"cap {ls.get('capped', 0)} "
           f"lowpay {ls.get('low_payout', 0)} costly {ls.get('too_costly', 0)} "
           f"abort {aborted} int {ls.get('interrupted', 0)} closed {ls.get('closed', 0)}")
    user = sum(ls.get(s, 0) for s in USER_STOPPED)
    if user:
        txt += f" user {user}"
    if st["offset_med_min"] is not None:
        txt += f" | entry {st['offset_med_min']:+.0f}m vs chan ({st['after_channel']}/{st['n_offsets']} after)"
    return txt


def group_lines(name, st, short=False):
    """One or two text lines for a group."""
    head = (f"{name}: {st['finished']}/{st['ladders']} lad, won@L {_won_text(st)} FL {st['full_loss']} | "
            f"{_l0_text(st)} | P&L {st['pnl']:+.2f}")
    if short:
        return [head]
    return [head + f" DD {st['dd']:.2f} risk {st['risk']:.2f}", "  " + _counts_text(st)]


def level_lines(st, max_level=mg.MAX_LEVEL):
    out = []
    for lv in range(max_level + 1):
        c = st["per_level"].get(lv)
        if not c:
            continue
        n = c["win"] + c["loss"]
        rate = f"{c['win'] / n:.0%}" if n else "n/a"
        out.append(f"  L{lv}: win {c['win']} loss {c['loss']} tie {c['tie']} ({rate})")
    return out


def build(ladders, orders, signals, compact=False, halted=False, now=None):
    """Report text. Per channel, a ladder counts for every channel whose signal it traded."""
    by_id = {x["id"]: x for x in ladders}
    orders_by = collections.defaultdict(list)
    for o in orders:
        orders_by[o["ladder_id"]].append(o)
    chans = collections.OrderedDict()
    for s in signals:
        chans.setdefault(s["channel"] or s["chat_id"] or "?", []).append(s)
    bal = next((o["balance_before"] for o in reversed(orders) if o["balance_before"] is not None), None)
    head = "PO DEMO (5m, $1 base, MG 7, entry next 5m boundary)"
    if bal is not None:
        head += f" | demo bal ${bal:,.2f}"
    out = [head]
    if halted:
        out.append("HALTED: data/HALT present, bot refuses to run")
    total = group_stats(ladders, orders, signals, now)
    out += group_lines("ALL", total)
    if not compact:
        out += level_lines(total)
    chan_blocks = []
    for name, sigs in chans.items():
        lids = sorted({s["ladder_id"] for s in sigs if s["ladder_id"] is not None and s["ladder_id"] in by_id})
        st = group_stats([by_id[i] for i in lids], [o for i in lids for o in orders_by[i]], sigs, now)
        chan_blocks.append((name, st))
        out += group_lines(name, st)
        if not compact:
            out += level_lines(st)
    text = "\n".join(out)
    if compact and len(text) > COMPACT_LIMIT:
        out = out[:1 + bool(halted)] + group_lines("ALL", total)
        for name, st in chan_blocks:
            out += group_lines(name, st, short=True)
        text = "\n".join(out)
        while len(text) > COMPACT_LIMIT and len(out) > 1:
            out.pop()
            text = "\n".join(out)
    return text


def _money(x):
    return f"-${abs(x):,.2f}" if x < 0 else f"+${x:,.2f}"


def _deepest(st):
    """Deepest level any ladder reached (won or lost) and how often."""
    levels = [lv for lv, c in st["per_level"].items() if sum(c.values())]
    if not levels:
        return None, 0
    top = max(levels)
    return top, sum(st["per_level"][top].values())


def plain(ladders, orders, signals, halted=False, now=None):
    """07:00 section in plain words (Snad 2026-12-01): balance, profit per day, where ladders won,
    deepest Martingale, biggest stake, biggest drop, then one line per source."""
    now = now or time.time()
    settled = [o for o in orders if o["result"] in ("win", "loss", "tie")]
    first = next((o["balance_before"] for o in orders if o["balance_before"] is not None), None)
    total = group_stats(ladders, orders, signals, now)
    out = ["💰 Pocket Option DEMO bot ($1 base, Martingale up to 7)"]
    if halted:
        out.append("⛔ HALTED: data/HALT present, the bot refuses to run")
    pnl_orders = round(sum(o["pnl"] or 0.0 for o in settled), 2)
    if first is not None:
        nowbal = first + pnl_orders
        out.append(f"Balance: ${first:,.2f} at start -> ${nowbal:,.2f} now "
                   f"({_money(pnl_orders)}, {pnl_orders / first:+.1%})")
    days = collections.defaultdict(lambda: [0, 0.0])
    for x in ladders:
        if x["aligned_entry_utc"] and (x["status"] in FINISHED or x["pnl"]):
            d = time.strftime("%d %b", time.gmtime(x["aligned_entry_utc"]))
            days[d][0] += 1
            days[d][1] += x["pnl"] or 0.0
    if days:
        out.append("Per day (UTC): " + " | ".join(f"{d} {_money(p)} ({n})" for d, (n, p) in days.items()))
    ls = total["lad_status"]
    stopped = [x for x in ladders if x["status"] in STOPPED]
    line = (f"Ladders: {total['finished']} finished, {ls.get('won', 0)} won, "
            f"{total['full_loss']} lost all the way")
    if stopped:
        line += f", {len(stopped)} stopped early ({_money(sum(x['pnl'] or 0.0 for x in stopped))})"
    out.append(line)
    names = {0: "direct"}
    won = " · ".join(f"{names.get(lv, f'MG{lv}')} {n}" for lv, n in sorted(total["won_at"].items()) if lv is not None)
    out.append(f"Won at: {won or '-'}")
    top, n_top = _deepest(total)
    stakes = [o["stake"] or 0.0 for o in settled]
    per_ladder = collections.defaultdict(float)
    for o in settled:
        per_ladder[o["ladder_id"]] += o["stake"] or 0.0
    if top is not None:
        out.append(f"Deepest Martingale: MG{top} ({n_top}x) | biggest stake ${max(stakes):,.2f} | "
                   f"most in one ladder ${max(per_ladder.values()):,.2f}")
    out.append(f"Biggest drop in balance: -${total['dd']:,.2f}")
    if total["l0_n"]:
        p = total["l0_k"] / total["l0_n"]
        be = mg.break_even(total["ratio"]) if total["ratio"] else None
        out.append(f"First entry right: {p:.0%} of {total['l0_n']}" + (f" (break-even {be:.0%})" if be else ""))
    by_id = {x["id"]: x for x in ladders}
    orders_by = collections.defaultdict(list)
    for o in orders:
        orders_by[o["ladder_id"]].append(o)
    chans = collections.OrderedDict()
    for s in signals:
        chans.setdefault(s["channel"] or s["chat_id"] or "?", []).append(s)
    if chans:
        out.append("Per source:")
    for name, sigs in chans.items():
        lids = sorted({s["ladder_id"] for s in sigs if s["ladder_id"] is not None and s["ladder_id"] in by_id})
        st = group_stats([by_id[i] for i in lids], [o for i in lids for o in orders_by[i]], sigs, now)
        dtop, _ = _deepest(st)
        txt = f"• {name}: {st['finished']} ladder{'' if st['finished'] == 1 else 's'}, {_money(st['pnl'])}"
        if dtop is not None:
            txt += f", deepest MG{dtop}"
        skipped = {k: st["sig_status"].get(k, 0) for k in ("late", "no_equivalent")}
        extra = [f"{v} {'late' if k == 'late' else 'not on PO'}" for k, v in skipped.items() if v]
        if extra:
            txt += " | skipped " + ", ".join(extra)
        out.append(txt)
    text = "\n".join(out)
    while len(text) > COMPACT_LIMIT and len(out) > 1:
        out.pop()
        text = "\n".join(out)
    return text


def main(argv=None):
    s = Settings.from_env()
    ap = argparse.ArgumentParser(prog="po_demo.report")
    ap.add_argument("--db", default=s.db_path)
    ap.add_argument("--compact", action="store_true")
    a = ap.parse_args(argv)
    halted = os.path.exists(os.path.join(os.path.dirname(os.path.abspath(a.db)), "HALT"))
    if not os.path.exists(a.db):
        print("PO DEMO: no data yet" + (" (HALTED)" if halted else ""))
        return 0
    ladders, orders, signals = load(a.db)
    if a.compact:
        print(plain(ladders, orders, signals, halted=halted))
    else:
        print(build(ladders, orders, signals, halted=halted))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
