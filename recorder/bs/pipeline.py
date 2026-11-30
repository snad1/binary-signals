"""Ingest messages (store raw, parse, attach results) and check outcomes against real prices."""
import json
import time

from . import parser as P
from . import prices
from .store import parser_cfg


def classify_source(asset, otc, cfg):
    if otc:
        return "otc", None
    a = cfg["assets"]
    if asset in (a.get("binance") or {}):
        return "binance", a["binance"][asset]
    if asset in (a.get("mt5") or []):
        return "mt5", asset
    return "unsupported", None


def ingest(con, ev, cfg, chat_id, msg_id, date_utc, text, reply_to=None, edit_utc=None):
    """Store raw message (+revision on edits), parse it, create signals / attach claimed results."""
    chat_id = str(chat_id)
    rev = 0
    if edit_utc:
        row = con.execute("SELECT MAX(revision) r, text FROM messages WHERE chat_id=? AND msg_id=?",
                          (chat_id, msg_id)).fetchone()
        if row and row["r"] is not None:
            last = con.execute("SELECT text FROM messages WHERE chat_id=? AND msg_id=? AND revision=?",
                               (chat_id, msg_id, row["r"])).fetchone()
            if last and last["text"] == text:
                return None
            rev = row["r"] + 1
    r = P.parse_message(text or "", date_utc, parser_cfg(cfg, chat_id))
    cur = con.execute("INSERT OR IGNORE INTO messages(chat_id,msg_id,revision,date_utc,edit_utc,reply_to,text,kind,note,created_utc)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (chat_id, msg_id, rev, date_utc, edit_utc, reply_to, text, r["kind"], r["note"], int(time.time())))
    if cur.rowcount == 0:
        return None
    mrow = cur.lastrowid
    ev.emit("message", chat_id=chat_id, msg_id=msg_id, revision=rev, kind=r["kind"], note=r["note"])
    if r["kind"] == "signal" and rev == 0:
        for i, s in enumerate(r["signals"]):
            dup = con.execute("SELECT msg_id FROM signals WHERE chat_id=? AND asset=? AND direction=? AND entry_utc=?",
                              (chat_id, s["asset"], s["direction"], s["entry_utc"])).fetchone()
            if dup:   # same channel re-posted / re-stated the same signal (e.g. a 'get ready' reply)
                con.execute("UPDATE messages SET note=? WHERE id=?", (f"duplicate of signal msg {dup[0]}", mrow))
                ev.emit("signal_duplicate", chat_id=chat_id, msg_id=msg_id, of_msg_id=dup[0])
                continue
            src, sym = classify_source(s["asset"], s["otc"], cfg)
            status = "pending" if src in ("binance", "mt5") else "unverifiable"
            note = {"otc": "broker OTC price, cannot be verified", "unsupported": "no price source for asset"}.get(src)
            con.execute("INSERT OR IGNORE INTO signals(message_id,chat_id,msg_id,idx,asset_raw,asset,source,symbol,direction,"
                        "expiry_s,entry_utc,tz,mg_entries,flags,status,status_note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (mrow, chat_id, msg_id, i, s["asset_raw"], s["asset"], src, sym, s["direction"], s["expiry_s"],
                         s["entry_utc"], s["tz"], json.dumps(s["mg_entries"]), json.dumps(s["flags"]), status, note))
            ev.emit("signal", chat_id=chat_id, msg_id=msg_id, idx=i, asset=s["asset"], source=src, direction=s["direction"],
                    entry_utc=s["entry_utc"], expiry_s=s["expiry_s"], mg=len(s["mg_entries"]), flags=s["flags"])
    elif r["kind"] == "signal" and rev > 0:
        ev.emit("signal_edited", chat_id=chat_id, msg_id=msg_id, revision=rev, note="edit of a signal message; original kept")
    res = r["result"]
    if r["kind"] == "signal" and res:      # result appended to (edited into) the signal post itself
        _attach_result(con, ev, cfg, chat_id, msg_id, edit_utc or date_utc, msg_id, res)
    elif r["kind"] == "result" or (rev > 0 and res):
        _attach_result(con, ev, cfg, chat_id, msg_id, edit_utc or date_utc, reply_to, res)
    con.commit()
    return r


DUP_RESULT_S = 300   # a same-claim result within 5 min of the latest signal's result = re-post


def _attach_result(con, ev, cfg, chat_id, msg_id, date_utc, reply_to, res):
    """Attach a channel result post to a signal of the SAME channel (chat_id).
    Reply -> that signal. Otherwise the channel's most recent signal (same asset if named) whose entry is
    at most attach_window_s before the post. If that signal already got the same result < 5 min ago, the post
    is a re-post and is NOT pushed onto an older signal; otherwise the newest unresolved signal is used.
    Recap re-posts (signal + result in the same minute, hours after the trade) are handled by _recap_signal."""
    win = int(cfg["checker"].get("attach_window_s", 7200))
    sig = None
    if reply_to:
        sig = con.execute("SELECT * FROM signals WHERE chat_id=? AND msg_id=? ORDER BY idx LIMIT 1",
                          (chat_id, reply_to)).fetchone()
    if sig is None:
        q = "SELECT * FROM signals WHERE chat_id=? AND entry_utc<=? AND entry_utc>=?"
        args = [chat_id, date_utc, date_utc - win]
        if res.get("asset"):
            _, rsym = classify_source(res["asset"], False, cfg)
            q += " AND (asset=? OR symbol=?)"
            args += [res["asset"], rsym or res["asset"]]
        sig = con.execute(q + " ORDER BY entry_utc DESC, msg_id DESC LIMIT 1", args).fetchone()
        if sig is not None and sig["claimed"] is not None and sig["claimed_msg_id"] != msg_id:
            prev = con.execute("SELECT MIN(date_utc) FROM messages WHERE chat_id=? AND msg_id=?",
                               (chat_id, sig["claimed_msg_id"])).fetchone()[0]
            if prev is not None and 0 <= date_utc - prev <= DUP_RESULT_S and sig["claimed"] == res["claim"]:
                # the same result re-posted right after the first one: do NOT push it onto an older signal
                ev.emit("result_duplicate", chat_id=chat_id, msg_id=msg_id, signal_id=sig["id"], claim=res)
                return
            sig = con.execute(q + " AND claimed IS NULL ORDER BY entry_utc DESC, msg_id DESC LIMIT 1", args).fetchone()
    if sig is None:
        sig = _recap_signal(con, ev, chat_id, msg_id, date_utc)
    if sig is None:
        ev.emit("result_unattached", chat_id=chat_id, msg_id=msg_id, claim=res)
        return
    if sig["claimed"] is not None and sig["claimed_msg_id"] != msg_id:   # reply to an already-resolved signal
        ev.emit("result_duplicate", chat_id=chat_id, msg_id=msg_id, signal_id=sig["id"], claim=res)
        return
    con.execute("UPDATE signals SET claimed=?, claimed_step=?, claimed_msg_id=? WHERE id=?",
                (res["claim"], res["step"], msg_id, sig["id"]))
    _update_mismatch(con, sig["id"])
    ev.emit("claim", chat_id=chat_id, signal_id=sig["id"], claim=res["claim"], step=res["step"], msg_id=msg_id)


def _recap_signal(con, ev, chat_id, msg_id, date_utc, max_gap_s=120):
    """A result posted (almost) together with its signal (recap re-post). If the entry is older than
    attach_window_s it is simply attached. If the signal's bare 'HH:MM' was resolved to the FUTURE (recap re-posts hours after the trade). A result cannot precede its entry, so the entry was
    the previous day: shift it (and its Martingale times) back 24 h and flag it. Same channel only."""
    s = con.execute("SELECT s.* FROM signals s JOIN messages m ON m.id=s.message_id WHERE s.chat_id=? "
                    "AND s.claimed IS NULL AND m.date_utc>=? AND m.date_utc<=? AND s.msg_id<? "
                    "ORDER BY s.msg_id DESC LIMIT 1", (chat_id, date_utc - max_gap_s, date_utc, msg_id)).fetchone()
    if s is None:
        return None
    if s["entry_utc"] <= date_utc:      # recap older than attach_window_s: just attach
        return s
    if s["entry_utc"] - 86400 > date_utc:
        return None
    mg = [t - 86400 for t in json.loads(s["mg_entries"] or "[]")]
    fl = json.loads(s["flags"] or "[]")
    fl = [f for f in fl if f != "posted_after_entry"] + ["day_shifted_by_result", "posted_after_entry"]
    con.execute("UPDATE signals SET entry_utc=?, mg_entries=?, flags=? WHERE id=?",
                (s["entry_utc"] - 86400, json.dumps(mg), json.dumps(fl), s["id"]))
    ev.emit("signal_day_shifted", chat_id=chat_id, signal_id=s["id"], old_entry=s["entry_utc"], msg_id=msg_id)
    return con.execute("SELECT * FROM signals WHERE id=?", (s["id"],)).fetchone()


def _update_mismatch(con, sid):
    s = con.execute("SELECT claimed, claimed_step, verified, verified_step FROM signals WHERE id=?", (sid,)).fetchone()
    if s["claimed"] and s["verified"]:
        mm = int(not (s["claimed"] == s["verified"] and
                      (s["claimed"] != "WIN" or s["claimed_step"] in (None, s["verified_step"]))))
        con.execute("UPDATE signals SET mismatch=? WHERE id=?", (mm, sid))


def _outcome(direction, p0, p1):
    if p1 == p0:
        return "TIE"
    up = p1 > p0
    return "WIN" if (up and direction == "CALL") or (not up and direction == "PUT") else "LOSS"


def check_due(con, ev, cfg, now=None, limit=500):
    """Check signals whose last possible expiry is older than settle_delay. Returns #checked."""
    now = int(now or time.time())
    pc = cfg["prices"]
    prices.configure(pc)
    settle = int(pc.get("settle_delay_s", 120))
    rows = con.execute("SELECT * FROM signals WHERE status='pending' ORDER BY entry_utc LIMIT ?", (limit,)).fetchall()
    due = []
    for s in rows:
        mg = json.loads(s["mg_entries"] or "[]")
        last_exp = max([s["entry_utc"]] + mg) + s["expiry_s"]
        if now >= last_exp + settle:
            due.append((s, [s["entry_utc"]] + mg))
    if not due:
        return 0
    # gather every time point (entry + expiry of every possible step); MT5 in one Wine call
    mt5_pts = sorted({(s["symbol"], t) for s, steps in due if s["source"] == "mt5"
                      for e in steps for t in (e, e + s["expiry_s"])})
    mt5_map = {}
    if mt5_pts:
        try:
            for pt, r in zip(mt5_pts, prices.mt5_prices_at(mt5_pts)):
                mt5_map[pt] = r
        except Exception as e:  # MT5 unavailable: leave pending, retry next round
            ev.emit("mt5_error", error=repr(e))
            due = [d for d in due if d[0]["source"] != "mt5"]
    bn_cache = {}

    def price(s, t):
        if s["source"] == "mt5":
            return mt5_map.get((s["symbol"], t))
        k = (s["symbol"], t)
        if k not in bn_cache:
            bn_cache[k] = prices.binance_price_at(s["symbol"], t)
        return bn_cache[k]

    n = 0
    for s, steps in due:
        verified, vstep, nodata = None, None, False
        for k, e in enumerate(steps):
            x = e + s["expiry_s"]
            p0, p1 = price(s, e), price(s, x)
            if not p0 or not p1:
                nodata = True
                break
            # hard no-lookahead assertions
            assert p0["data_ms"] <= e * 1000 and p1["data_ms"] <= x * 1000, "lookahead"
            out = _outcome(s["direction"], p0["price"], p1["price"])
            prec = "1s" if p0["precision"] == p1["precision"] == "1s" else "1m"
            con.execute("INSERT OR REPLACE INTO trades(signal_id,step,direction,entry_utc,expiry_utc,entry_price,exit_price,"
                        "entry_data_ms,exit_data_ms,precision,outcome) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (s["id"], k, s["direction"], e, x, p0["price"], p1["price"], p0["data_ms"], p1["data_ms"], prec, out))
            ev.emit("trade_checked", signal_id=s["id"], step=k, outcome=out, precision=prec,
                    entry_price=p0["price"], exit_price=p1["price"])
            if out == "WIN":
                verified, vstep = "WIN", k
                break
            if out == "TIE":
                verified, vstep = "TIE", k
                break
            verified, vstep = "LOSS", k
        if nodata and verified is None:
            con.execute("UPDATE signals SET status='no_data', status_note='no price data (market closed / gap)' WHERE id=?", (s["id"],))
        else:
            note = "partial: later MG step had no data" if nodata else None
            con.execute("UPDATE signals SET status='checked', verified=?, verified_step=?, status_note=? WHERE id=?",
                        (verified, vstep, note, s["id"]))
            _update_mismatch(con, s["id"])
        n += 1
    con.commit()
    return n
