#!/usr/bin/env python3
"""Daily summary text for Telegram (printed to stdout; the server Hermes cron delivers it).
Short: yesterday + to-date + verdict. Paper only."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs import report  # noqa
from bs.store import load_config, connect  # noqa


def main():
    cfg = load_config()
    if not os.path.exists(cfg["paths"]["db"]):
        print("binary-signals: no data yet (Telegram login / channel not configured).")
        return
    con = connect(cfg["paths"]["db"])
    full = report.build(con, cfg, days=2).splitlines()
    n = con.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    last = con.execute("SELECT MAX(date_utc) FROM messages").fetchone()[0]
    head = f"📊 Binary signals PAPER test — {time.strftime('%Y-%m-%d', time.gmtime())}"
    stale = ""
    if last and time.time() - last > 36 * 3600:
        stale = "\n⚠️ no channel messages for >36h (service down or channel quiet?)"
    print(head + stale)
    print("\n".join(full[1:]) if n else "No signals recorded yet.")


if __name__ == "__main__":
    main()
