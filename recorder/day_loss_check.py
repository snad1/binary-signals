#!/usr/bin/env python3
"""'Wait for the day's first loss' check on each channel's CLAIMED results, one section per channel.

Usage: day_loss_check.py [--days 30] [--channel ID|label] [--yesterday]
  --yesterday   only print each channel's level sequence for yesterday (channel time)
Levels: 0 = direct win, 1-3 = won at that Martingale level, G = won at unstated gale,
        L = loss posted, X = no result posted, C = cancelled.
"""
import argparse
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs import claims  # noqa
from bs.store import load_config, connect  # noqa


def run(seq, days, is_loss, label):
    L = [f"  == loss = {label} =="]
    nl = sum(1 for _, l in seq if is_loss(l))
    nod = sum(1 for ls in days.values() if not any(is_loss(l) for l in ls))
    b2b = sum(1 for i in range(1, len(seq)) if is_loss(seq[i][1]) and is_loss(seq[i - 1][1]))
    L.append(f"  losses: {nl} over {len(days)} days; days with no loss: {nod}; back-to-back: {b2b}")
    for K in (1, 2, 3, 5):
        t = w = 0
        for ls in days.values():
            idx = next((i for i, l in enumerate(ls) if is_loss(l)), None)
            if idx is None:
                continue
            for l in ls[idx + 1: idx + 1 + K]:
                t += 1
                w += (not is_loss(l))
        pct = f" ({w / t:.0%})" if t else ""
        L.append(f"  after the day's 1st loss, next {K} same day: {w}/{t} won{pct}")
    return L


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--channel", default=None)
    ap.add_argument("--yesterday", action="store_true")
    a = ap.parse_args()
    cfg = load_config()
    con = connect(cfg["paths"]["db"])
    for chat_id, label, chan in claims.pick_channels(con, cfg, a.channel):
        seqs, info = claims.load(con, chat_id, chan, a.days)
        seqs = [s for s in seqs if s["level"] != "C"]
        days = claims.per_day_levels(seqs)
        if a.yesterday:
            y = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=info["off"])).date() - dt.timedelta(days=1)
            ls = days.get(y, [])
            print(f"{label} {y}: " + (" ".join(claims.code(l) for l in ls) if ls else "no signals"))
            continue
        seq = [(s["day"], s["level"]) for s in seqs]
        print(f"## {label} ({len(seq)} signals, {len(days)} days)")
        print("\n".join(run(seq, days, lambda l: l != 0, "first entry lost (needed Martingale)")))
        print("\n".join(run(seq, days, lambda l: l in ("X", "L"), "full loss (loss posted / no result)")))
        print("  per-day sequence (0=direct win, 1-3=Martingale level, G=gale, L=loss, X=no result):")
        for d, ls in sorted(days.items()):
            print(f"  {d} " + " ".join(claims.code(l) for l in ls))
        print()


if __name__ == "__main__":
    main()
