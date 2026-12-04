"""The channels' own claimed results (paper, unverified) for a range, from a snapshot of signals.db.

Uses the recorder's `bs.claims` (imported, not copied), so the numbers equal the retired 07:00 appendix
(`claimed_strategy.py --compact`) and `day_loss_check.py --yesterday` for the same window. Each channel's timezone,
Martingale depth and expiry come from the `channels` table the recorder writes from its config.yaml at start, which
is what those scripts read from config.yaml.
"""
import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta

from recorder.bs import claims

from ..snapshot import ro_uri


def _cfg(con: sqlite3.Connection) -> dict:
    """A recorder config holding just the channels, rebuilt from signals.db's `channels` table."""
    try:
        rows = con.execute("SELECT chat_id, label, tz, expiry_s, max_mg FROM channels ORDER BY rowid").fetchall()
    except sqlite3.Error:
        rows = []
    chans = []
    for r in rows:
        c = {"id": str(r["chat_id"]), "label": r["label"] or str(r["chat_id"])}
        if r["tz"]:
            c["tz"] = r["tz"]
        if r["expiry_s"] is not None:
            c["expiry_s"] = int(r["expiry_s"])
        if r["max_mg"] is not None:
            c["max_mg"] = int(r["max_mg"])
        chans.append(c)
    return {"channels": chans}


def channel_block(con: sqlite3.Connection, chat_id: str, label: str, chan: dict, start: float | None,
                  end: float | None, now: int) -> dict:
    """One channel's claims for [start, end): the recorder's stats, its compact report lines, the level sequence
    per channel-local day as posted, and yesterday's sequence (channel time, as `day_loss_check --yesterday`)."""
    seqs, info = claims.load(con, chat_id, chan, 0, now=now, since=start if start is not None else 0, until=end)
    st = claims.stats(seqs, info)
    w, t = claims.after_first_loss(seqs)
    decided = [s for s in seqs if s["level"] != "C"]
    per_day = claims.per_day_levels(decided)
    m = st["max_mg"]
    int_keys = sorted(k for k in st["lv"] if isinstance(k, int))
    levels = [{"level": str(k), "count": st["lv"].get(k, 0)} for k in range(0, max([m, *int_keys]) + 1)]
    levels += [{"level": k, "count": st["lv"][k]} for k in ("G", "L", "X", "C") if st["lv"].get(k, 0)]
    yday = (datetime.fromtimestamp(now + info["off"], UTC).date() - timedelta(days=1))
    return {
        "chat_id": str(chat_id), "label": label, "tz": chan.get("tz", "UTC+0"), "max_mg": m,
        "signals": st["n"], "decided": st["dec"], "per_day": st["per_day"], "span_days": st["span"],
        "otc": st["otc"], "deriv": st["map"], "late": st["late"],
        "first_entry": {"wins": st["w0"], "n": st["dec"], "rate": st["p0"] if st["dec"] else None,
                        "ci_low": st["ci0"][0] if st["dec"] else None, "ci_high": st["ci0"][1] if st["dec"] else None,
                        "break_even": 1.0 / (1.0 + claims.PAYOUT)},
        "sequences_won": {"wins": st["won"], "n": st["dec"], "rate": st["ps"] if st["dec"] else None,
                          "ci_low": st["cis"][0] if st["dec"] else None, "ci_high": st["cis"][1] if st["dec"] else None,
                          "break_even": claims.break_even_seq(m)},
        "break_even_l7": claims.break_even_seq(7), "full_loss_l7_units": claims.full_loss(7),
        "levels": levels, "no_result": st["X"], "losses_posted": st["L"], "cancelled": st["C"],
        "pending": st["pending"], "after_first_full_loss": {"won": w, "taken": t},
        "posts_results": any(s["level"] != "X" for s in decided),
        "days": [{"day": d.isoformat(), "sequence": " ".join(claims.code(lv) for lv in ls)}
                 for d, ls in sorted(per_day.items())],
        "yesterday": {"day": yday.isoformat(),
                      "sequence": " ".join(claims.code(lv) for lv in per_day[yday]) if per_day.get(yday) else None},
        "report_lines": claims.section(label, st, compact=True, seqs=seqs),
    }


def accuracy_claims(path: str) -> dict[int, int]:
    """signal id -> the source's own 'Accuracy: NN%' claim (PocketSignals cards, parser flag `accuracy_NN`)."""
    out: dict[int, int] = {}
    con = sqlite3.connect(ro_uri(path), uri=True, timeout=5)
    try:
        rows = con.execute("SELECT id, flags FROM signals WHERE flags LIKE '%accuracy_%'").fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    for sid, flags in rows:
        try:
            parsed = json.loads(flags or "[]")
        except ValueError:
            continue
        for f in parsed if isinstance(parsed, list) else []:
            if isinstance(f, str) and f.startswith("accuracy_") and f[9:].isdigit():
                out[int(sid)] = int(f[9:])
    return out


def claims_report(path: str, start: float | None, end: float | None, now: float | None = None) -> dict:
    """Every channel's claims block for [start, end) (start None: all time, end None: up to now)."""
    now_i = int(now or time.time())
    con = sqlite3.connect(ro_uri(path), uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        try:
            chans = claims.pick_channels(con, _cfg(con))
        except sqlite3.Error:
            chans = []
        blocks = [channel_block(con, cid, label, chan, start, end, now_i) for cid, label, chan in chans]
    finally:
        con.close()
    return {"range": {"start": start, "end": end}, "generated_at": float(now_i), "payout": claims.PAYOUT,
            "channels": blocks}
