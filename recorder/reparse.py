#!/usr/bin/env python3
"""Re-parse every stored raw message with the current parser/config (after a parser or channel-config change).

Rebuilds `signals` (and clears verified `trades` + `ledger`, which the checker/ledger then rebuild) from the
raw `messages` table, oldest first, channel by channel. Raw messages are never lost: they are re-inserted
unchanged (same chat_id, msg_id, revision, dates, text). BACK UP data/signals.db first.

  venv/bin/python reparse.py --yes            all channels
  venv/bin/python reparse.py --yes --chat 3669697680
Stop binary-signals while it runs (systemctl stop binary-signals).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs import pipeline, ledger  # noqa
from bs.store import load_config, connect, Events  # noqa


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--chat", default=None)
    a = ap.parse_args()
    if not a.yes:
        sys.exit("refusing without --yes (back up data/signals.db first)")
    cfg = load_config()
    con = connect(cfg["paths"]["db"])
    ev = Events(cfg["paths"]["events"])
    where, args = ("WHERE chat_id=?", (a.chat,)) if a.chat else ("", ())
    msgs = [dict(r) for r in con.execute(f"SELECT * FROM messages {where} ORDER BY chat_id, date_utc, msg_id, revision", args)]
    sids = [r[0] for r in con.execute(f"SELECT id FROM signals {where}", args)]
    con.executemany("DELETE FROM trades WHERE signal_id=?", [(i,) for i in sids])
    con.execute(f"DELETE FROM signals {where}", args)
    con.execute(f"DELETE FROM messages {where}", args)
    con.execute("DELETE FROM ledger")
    con.commit()
    for m in msgs:
        pipeline.ingest(con, ev, cfg, m["chat_id"], m["msg_id"], m["date_utc"], m["text"] or "",
                        reply_to=m["reply_to"], edit_utc=m["edit_utc"] if m["revision"] else None)
    con.commit()
    ev.emit("reparse", messages=len(msgs), chat=a.chat)
    n = con.execute(f"SELECT COUNT(*) FROM signals {where}", args).fetchone()[0]
    print(f"re-parsed {len(msgs)} messages -> {n} signals")
    ledger.rebuild(con, ev, cfg)


if __name__ == "__main__":
    main()
