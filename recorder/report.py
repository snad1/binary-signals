#!/usr/bin/env python3
"""Print the report, one section per channel.
report.py [--days N] [--db PATH] [--rebuild] [--channel ID|label] [--all]
  --rebuild  re-runs the paper ledger first   --all  one combined report over every channel (old behaviour)
Each channel section = verified (real-price) report for its non-OTC signals + its claimed-results block."""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs import report, ledger, claims  # noqa
from bs.store import load_config, connect, Events  # noqa


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--db", default=None)
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--channel", default=None, help="channel id (-100..., bare) or part of its label")
    ap.add_argument("--all", action="store_true", help="single combined report (all channels together)")
    a = ap.parse_args()
    cfg = load_config()
    con = connect(a.db or cfg["paths"]["db"])
    if a.rebuild:
        ledger.rebuild(con, Events(cfg["paths"]["events"]), cfg)
    if a.all:
        print(report.build(con, cfg, days=a.days))
        return
    chans = claims.pick_channels(con, cfg, a.channel)
    if not chans:
        print("no such channel")
    for chat_id, label, chan in chans:
        print("=" * 70)
        print(report.build(con, cfg, days=a.days, chat_id=chat_id, label=label))
        seqs, info = claims.load(con, chat_id, chan, a.days)
        print("")
        print("\n".join(claims.section(label + " - CLAIMED by the channel", claims.stats(seqs, info))))
        print("")


if __name__ == "__main__":
    main()
