"""Helpers for the analytics tests: the 07:00 report text rebuilt from the dashboard's numbers, and a recorder
signals.db with known claims, built with the recorder's own schema."""
import json
import os
from datetime import UTC, datetime

from po_demo import report
from recorder.bs import store as rstore

NAMES = {0: "direct"}


def _money(x):
    return f"-${abs(x):,.2f}" if x < 0 else f"+${x:,.2f}"


def render_plain(s: dict, halted: bool = False) -> str:
    """po_demo.report.plain() written from an /api/analytics summary: equal text means equal numbers."""
    out = ["💰 Pocket Option DEMO bot ($1 base, Martingale up to 7)"]
    if halted:
        out.append("⛔ HALTED: data/HALT present, the bot refuses to run")
    b = s["balance"]
    if b["start"] is not None:
        out.append(f"Balance: ${b['start']:,.2f} at start -> ${b['start'] + b['pnl']:,.2f} now "
                   f"({_money(b['pnl'])}, {b['pnl'] / b['start']:+.1%})")
    if s["per_day"]:
        days = [(datetime.strptime(d["date"], "%Y-%m-%d").replace(tzinfo=UTC).strftime("%d %b"), d)
                for d in s["per_day"]]
        out.append("Per day (UTC): " + " | ".join(f"{label} {_money(d['pnl'])} ({d['ladders']})" for label, d in days))
    lad = s["ladders"]
    line = f"Ladders: {lad['finished']} finished, {lad['won']} won, {lad['full_loss']} lost all the way"
    if lad["stopped_early"]:
        line += f", {lad['stopped_early']} stopped early ({_money(lad['stopped_early_pnl'])})"
    out.append(line)
    won = " · ".join(f"{NAMES.get(w['level'], 'MG' + str(w['level']))} {w['count']}" for w in s["wins_per_level"])
    out.append(f"Won at: {won or '-'}")
    if s["deepest"]["level"] is not None:
        out.append(f"Deepest Martingale: MG{s['deepest']['level']} ({s['deepest']['count']}x) | biggest stake "
                   f"${s['biggest_stake']:,.2f} | most in one ladder ${s['most_in_one_ladder']:,.2f}")
    out.append(f"Biggest drop in balance: -${s['biggest_drop']:,.2f}")
    fe = s["first_entry"]
    if fe["n"]:
        out.append(f"First entry right: {fe['wins'] / fe['n']:.0%} of {fe['n']}"
                   + (f" (break-even {fe['break_even']:.0%})" if fe["break_even"] else ""))
    if s["channels"]:
        out.append("Per source:")
    for c in s["channels"]:
        txt = f"• {c['name']}: {c['finished']} ladder{'' if c['finished'] == 1 else 's'}, {_money(c['pnl'])}"
        if c["deepest_level"] is not None:
            txt += f", deepest MG{c['deepest_level']}"
        extra = [f"{n} {label}" for n, label in ((c["skipped_late"], "late"),
                                                 (c["skipped_no_equivalent"], "not on PO")) if n]
        if extra:
            txt += " | skipped " + ", ".join(extra)
        out.append(txt)
    text = "\n".join(out)
    while len(text) > report.COMPACT_LIMIT and len(out) > 1:
        out.pop()
        text = "\n".join(out)
    return text


CHANNELS = [
    {"id": 1001, "label": "Alpha", "tz": "UTC-3", "max_mg": 2, "expiry_s": 300},
    {"id": 1002, "label": "Beta", "tz": "UTC+0", "max_mg": 3, "expiry_s": 300},
]


def build_signals_db(path: str, now: float) -> str:
    """Two channels over the last six days: Alpha posts results (direct wins, Martingale wins, an unstated gale, a
    loss, a cancel, a missing result, late and OTC posts), Beta never posts any. The recorder writes its
    `channels` table from config.yaml; this writes the same rows."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = rstore.connect(path)
    for c in rstore.channels({"channels": CHANNELS}):
        rstore.save_channel(con, c)
    day0 = int(now // 86400) * 86400 - 6 * 86400
    alpha = [("WIN", 0), ("WIN", 1), ("WIN", 0), ("LOSS", None), ("WIN", None), (None, None), ("CANCEL", None),
             ("WIN", 2), ("WIN", 0), (None, None), ("WIN", 0), ("WIN", 1)]
    mid = 0
    for chat, label, results in (("1001", "Alpha", alpha), ("1002", "Beta", [(None, None)] * 7)):
        for i, (claimed, step) in enumerate(results):
            mid += 1
            entry = day0 + (i // 2) * 86400 + 3600 * (5 + 3 * (i % 2)) + 600
            posted = entry - 120 if i % 4 else entry + 60
            con.execute("INSERT INTO messages(chat_id,msg_id,date_utc,text,kind,created_utc) VALUES (?,?,?,?,?,?)",
                        (chat, mid, posted, f"{label} card {i}", "signal", posted))
            msg_rowid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
            flags = ["posted_after_entry"] if posted >= entry else []
            asset = "EURUSD" if i % 3 else "EURUSD OTC"
            con.execute("INSERT INTO signals(message_id,chat_id,msg_id,idx,asset_raw,asset,source,direction,"
                        "expiry_s,entry_utc,mg_entries,flags,status,claimed,claimed_step) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (msg_rowid, chat, mid, 0, asset, "EURUSD", "otc" if i % 3 == 0 else "real", "CALL", 300,
                         entry, json.dumps([entry + 300, entry + 600]), json.dumps(flags), "pending", claimed, step))
    con.commit()
    con.close()
    return path


def recorder_config(path: str, db: str) -> str:
    import yaml
    with open(path, "w") as f:
        yaml.safe_dump({"channels": CHANNELS, "paths": {"db": db, "events": db + ".events.jsonl"},
                        "parser": {"default_tz": "UTC+0"}}, f)
    return path
