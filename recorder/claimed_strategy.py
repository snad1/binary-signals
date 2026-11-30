#!/usr/bin/env python3
"""Paper test of the channels' OWN claimed results, one section per channel.

The channels trade mostly broker OTC pairs, which no outside price feed can verify, so this uses what each
channel posts: every signal is matched (same channel only) to its result post ('WIN⁰/¹/²/³', 'DIRECT WIN',
'WIN WITH GALE', 'LOSS'). A signal with no result posted is counted as a full loss. Days run on each
channel's own timezone.

Per channel: signals/day, OTC share, Deriv-mappable share, claimed first-entry win rate (Wilson 95% CI),
claimed level distribution, sequences with no result posted, what Martingale levels 4-7 would mean, and
strategies (PAPER, 1 unit stakes, payout 85%):
  A  every signal, first entry only, no Martingale
  B  per day: wait for the first first-entry loss, then take the next K signals (first entry only)
  C  channel style: every signal with Martingale up to the channel's own max level
Usage: venv/bin/python claimed_strategy.py [--days N] [--k 5] [--channel ID|label] [--compact]
"""
import argparse
import collections
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs import claims  # noqa
from bs.claims import PAYOUT, wilson, mg_stakes  # noqa
from bs.store import load_config, connect  # noqa


def strategies(seqs, st, k):
    L = []
    dec = [s for s in seqs if s["level"] != "C"]
    n = len(dec)
    if not n:
        return L
    first = [s["level"] == 0 for s in dec]
    w = sum(first)
    L.append(f"  A every signal, no Martingale: P&L {w * PAYOUT - (n - w):+.2f} units on {n} trades")
    days = collections.defaultdict(list)
    for s in dec:
        days[s["day"]].append(s["level"])
    t = bw = 0
    for ls in days.values():
        idx = next((i for i, l in enumerate(ls) if l != 0), None)
        if idx is None:
            continue
        for l in ls[idx + 1: idx + 1 + k]:
            t += 1
            bw += (l == 0)
    lo, hi = wilson(bw, t)
    L.append(f"  B wait for day's first loss, then next {k}: {bw}/{t} = {bw / max(1, t):.1%} (95% {lo:.0%}-{hi:.0%})"
             f" -> P&L {bw * PAYOUT - (t - bw):+.2f} units")
    m = st["max_mg"]
    full = sum(mg_stakes(m))
    c_pnl = sum(PAYOUT if s["level"] not in ("X", "L") else -full for s in dec)
    L.append(f"  C channel style, Martingale to {m} levels: {st['won']}/{n} sequences won -> P&L {c_pnl:+.2f} units"
             f" (one full loss = {full:.1f} units)")
    prev = collections.Counter()
    for i in range(1, n):
        prev[(first[i - 1], first[i])] += 1
    nl = prev[(False, True)] + prev[(False, False)]
    nw = prev[(True, True)] + prev[(True, False)]
    L.append(f"  check: P(win | previous lost) {prev[(False, True)] / max(1, nl):.0%} (n={nl}) vs "
             f"P(win | previous won) {prev[(True, True)] / max(1, nw):.0%} (n={nw}); "
             f"first-entry losses/day {sum(1 for f in first if not f) / max(1, len(days)):.1f} over {len(days)} days")
    return L


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--channel", default=None, help="channel id (-100..., bare) or part of its label")
    ap.add_argument("--compact", action="store_true", help="short block per channel (daily Telegram report)")
    a = ap.parse_args()
    cfg = load_config()
    con = connect(cfg["paths"]["db"])
    chans = claims.pick_channels(con, cfg, a.channel)
    if not chans:
        print("no such channel")
        return
    if a.compact:
        print("lv: 0=direct win, 1-3=MG level, G=gale (level unstated), L=loss posted, X=no result posted")
    else:
        print(f"CHANNEL-CLAIMED RESULTS (mostly OTC, unverifiable) - last {a.days} days, per channel")
    for chat_id, label, chan in chans:
        seqs, info = claims.load(con, chat_id, chan, a.days)
        st = claims.stats(seqs, info)
        out = claims.section(label, st, compact=a.compact, seqs=seqs)
        if not a.compact:
            out += strategies(seqs, st, a.k)
        print("\n".join(out))
        if not a.compact:
            print()
    if not a.compact:
        print("Note: these are the channels' own claims on broker-made OTC prices; no money until a manual "
              "DEMO run on the broker confirms them.")


if __name__ == "__main__":
    main()
