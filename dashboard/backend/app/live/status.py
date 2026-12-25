"""Live view of the demo bot (Epic 6), built from read-only snapshots of po_demo.db and signals.db.

Nothing here opens the bot's live files: callers pass the path of a Snapshot copy. Stakes come from po_demo.mg (the
bot's own math), and the base stake and Martingale depth from po_demo.config defaults, which is what the live bot
runs today (its config.json does not set them).
"""
import math
import os
import re
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from po_demo import mg, report
from po_demo.config import Settings as BotSettings
from po_demo.store import OPEN_ORDER_STATES

from ..snapshot import ro_uri

ACTIVE = ("running", "scheduled")
RECENT_LIMIT = 20
# a signal this old that the bot has not touched counts as missed (covers the bot's 5 s poll and the copies' lag)
SIGNAL_GRACE_S = 60.0
# meta keys a bot heartbeat would use; the bot writes none today (only last_signal_id)
HEARTBEAT_KEYS = ("heartbeat_utc", "heartbeat")
HOLD_RE = re.compile(r"^holding at level (\d+): payout ([0-9.]+|None)% < ([0-9.]+)%")
_BOT = BotSettings()
BOT_BASE_STAKE = _BOT.base_stake
BOT_MAX_LEVEL = _BOT.max_level
# ladders written before flexible expiry have no expiry column: they all ran 5 minutes
DEFAULT_EXPIRY_S = 300

Row = dict


def halt_path(po_demo_db: str) -> str:
    """The bot's HALT file sits next to its database (po_demo.config: <root>/data/HALT)."""
    return os.path.join(os.path.dirname(os.path.abspath(po_demo_db)), "HALT")


def halted(po_demo_db: str) -> bool:
    return os.path.exists(halt_path(po_demo_db))


def _rows(con: sqlite3.Connection, sql: str, args: Iterable = ()) -> list[Row]:
    return [dict(r) for r in con.execute(sql, tuple(args))]


def _connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(ro_uri(path), uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _in(ids: Iterable) -> str:
    return ",".join("?" * len(list(ids)))


def parse_hold(note: str | None) -> dict | None:
    """`holding at level N: payout X% < Y%` (bot.py) as {level, payout_pct, below_pct}; None for any other note."""
    m = HOLD_RE.match(note or "")
    if not m:
        return None
    return {"level": int(m.group(1)), "payout_pct": None if m.group(2) == "None" else float(m.group(2)),
            "below_pct": float(m.group(3))}


def _ratio(pct: float | None) -> float | None:
    return pct / 100.0 if pct else None


def _stake_exact(level: int, lost: float, base: float, r: float | None) -> float | None:
    if level == 0:
        return base
    return None if r is None else mg.next_stake_exact(lost, base, r)


def ladder_view(lad: Row, orders: list[Row], max_level: int = BOT_MAX_LEVEL,
                default_base: float = BOT_BASE_STAKE) -> dict:
    """One running or scheduled ladder: the order in flight, the hold state, what is staked so far and what the
    next level would cost.

    The bot sizes level k as (losses so far + base x r) / r with the losses carried unrounded, so they are replayed
    here the same way from each lost order's payout; at a constant payout the result equals mg.ladder exactly.
    `next` is the level the bot places after the order in flight loses, or, with nothing in flight, the level it
    is waiting to place; its payout is the newest one known (the payout at that moment is only known to the bot).
    """
    placed = [o for o in orders if o["status"] != "failed"]
    base = placed[0]["stake"] if placed and placed[0]["level"] == 0 else default_base
    in_flight = next((o for o in reversed(placed) if o["status"] in OPEN_ORDER_STATES), None)
    lost_exact, last_pct = 0.0, lad.get("payout_pct")
    for o in placed:
        if o["payout_pct"]:
            last_pct = o["payout_pct"]
        if o is in_flight or o["result"] != "loss":
            continue
        se = _stake_exact(o["level"], lost_exact, base, _ratio(o["payout_pct"]))
        lost_exact += se if se is not None else o["stake"] or 0.0
    staked = round(sum(o["stake"] or 0.0 for o in placed), 2)
    lost = round(-sum(o["pnl"] or 0.0 for o in placed if o["result"] == "loss"), 2)
    hold = parse_hold(lad.get("note")) if lad["status"] == "running" and in_flight is None else None
    if hold is not None:
        # the hold began when the last order settled
        closes = [o["close_utc"] for o in placed if o["close_utc"]]
        hold["since_utc"] = max(closes) if closes else lad.get("started_utc")

    if in_flight is not None:
        level, attempt = in_flight["level"], in_flight["attempt"]
        se = _stake_exact(level, lost_exact, base, _ratio(in_flight["payout_pct"]))
        lost_after = lost_exact + (se if se is not None else in_flight["stake"] or 0.0)
        next_level = level + 1
    else:
        last = placed[-1] if placed else None
        if hold is not None:
            level, attempt = hold["level"], 0
        elif last is None:
            level, attempt = 0, 0
        elif last["result"] == "tie" and last["attempt"] == 0:
            level, attempt = last["level"], 1
        else:
            level, attempt = last["level"] + 1, 0
        lost_after, next_level = lost_exact, level

    nxt = None
    if next_level <= max_level:
        se = _stake_exact(next_level, lost_after, base, _ratio(last_pct))
        if se is not None:
            stake = mg.round_cents(se)
            nxt = {"level": next_level, "stake": stake, "payout_pct": last_pct if next_level else None,
                   "staked_after": round(staked + stake, 2)}
    order = None if in_flight is None else {
        "level": in_flight["level"], "attempt": in_flight["attempt"], "stake": in_flight["stake"],
        "payout_pct": in_flight["payout_pct"], "status": in_flight["status"], "open_utc": in_flight["open_utc"],
        "expected_close_utc": in_flight["expected_close_utc"]}
    return {
        "id": lad["id"], "status": lad["status"], "asset": lad["asset"], "direction": lad["direction"],
        "channel": lad["channel"] or lad["chat_id"], "created_utc": lad["created_utc"],
        "entry_utc": lad["aligned_entry_utc"], "started_utc": lad["started_utc"], "payout_at_entry": lad["payout_pct"],
        "level": level, "attempt": attempt, "max_level": max_level, "base_stake": base, "order": order,
        "holding": hold, "note": lad["note"], "staked": staked, "lost": lost, "next": nxt,
        "expiry_s": lad.get("expiry_s") or DEFAULT_EXPIRY_S, "expiry_source": lad.get("expiry_source") or "money",
        "instant": bool(lad.get("instant")),
    }


@dataclass
class BotData:
    running: list[dict]
    recent: list[dict]
    counts: dict[str, int]
    last_activity: tuple[float, str] | None
    heartbeat: float | None
    balance: dict | None
    today: dict
    chat_ids: list[str]
    # ladders and P&L from the account's newest fresh start on (None without one)
    since_epoch: dict | None = None


def _activity(con: sqlite3.Connection) -> tuple[list[tuple[float, str]], float | None]:
    o = con.execute("SELECT MAX(open_utc), MAX(close_utc) FROM orders").fetchone()
    lad = con.execute("SELECT MAX(created_utc), MAX(started_utc), MAX(ended_utc) FROM ladders").fetchone()
    seen = con.execute("SELECT MAX(seen_utc) FROM signals_seen").fetchone()[0]
    hb = None
    for k in HEARTBEAT_KEYS:
        r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        try:
            hb = float(r[0]) if r else None
        except (TypeError, ValueError):
            hb = None
        if hb is not None:
            break
    marks = [(o[0], "order opened"), (o[1], "order closed"), (lad[0], "ladder created"),
             (lad[1], "ladder started"), (lad[2], "ladder ended"), (seen, "signal seen"), (hb, "heartbeat")]
    return [(t, what) for t, what in marks if t is not None], hb


def day_start(now: float) -> float:
    return math.floor(now / 86_400) * 86_400


def read_bot(path: str, now: float, max_level: int = BOT_MAX_LEVEL, recent_limit: int = RECENT_LIMIT,
             since: float | None = None) -> BotData:
    """Everything the Live page shows from a po_demo.db snapshot. Raises sqlite3.Error on an unreadable copy.
    `since` (the account's newest fresh start): Today never counts a ladder that entered before it, and
    `since_epoch` sums the ladders from it on."""
    con = _connect(path)
    try:
        active = _rows(con, f"SELECT * FROM ladders WHERE status IN ({_in(ACTIVE)}) "
                            "ORDER BY COALESCE(aligned_entry_utc, created_utc), id", ACTIVE)
        ids = [x["id"] for x in active]
        by_lad: dict[int, list[Row]] = {i: [] for i in ids}
        if ids:
            for o in _rows(con, f"SELECT * FROM orders WHERE ladder_id IN ({_in(ids)}) "
                                "ORDER BY ladder_id, level, attempt, id", ids):
                by_lad[o["ladder_id"]].append(o)
        running = [ladder_view(x, by_lad[x["id"]], max_level) for x in active]

        recent = _rows(con, f"SELECT * FROM ladders WHERE status NOT IN ({_in(ACTIVE)}) "
                            "ORDER BY COALESCE(ended_utc, created_utc) DESC, id DESC LIMIT ?",
                       (*ACTIVE, recent_limit))
        rids = [x["id"] for x in recent]
        agg = {}
        if rids:
            for r in con.execute(f"SELECT ladder_id, COUNT(*), SUM(stake), MAX(stake) FROM orders "
                                 f"WHERE ladder_id IN ({_in(rids)}) AND status != 'failed' GROUP BY ladder_id", rids):
                agg[r[0]] = (r[1], round(r[2] or 0.0, 2), r[3])
        recent_out = [{
            "id": x["id"], "status": x["status"], "asset": x["asset"], "direction": x["direction"],
            "channel": x["channel"] or x["chat_id"], "entry_utc": x["aligned_entry_utc"], "ended_utc": x["ended_utc"],
            "final_level": x["final_level"], "pnl": x["pnl"], "payout_at_entry": x["payout_pct"], "note": x["note"],
            "orders": agg.get(x["id"], (0, 0.0, None))[0], "staked": agg.get(x["id"], (0, 0.0, None))[1],
            "biggest_stake": agg.get(x["id"], (0, 0.0, None))[2],
            "expiry_s": x.get("expiry_s") or DEFAULT_EXPIRY_S, "instant": bool(x.get("instant")),
        } for x in recent]

        marks, hb = _activity(con)
        last = max(marks) if marks else None
        b = con.execute("SELECT balance_before, open_utc FROM orders WHERE balance_before IS NOT NULL "
                        "ORDER BY id DESC LIMIT 1").fetchone()
        start = day_start(now)
        # same rule as the summary's per-day P&L: a ladder counts on the UTC day of its aligned entry once it has
        # finished or has a P&L
        done = f"(status IN ({_in(report.FINISHED)}) OR COALESCE(pnl, 0) != 0)"
        tl = con.execute(f"SELECT COUNT(*), COALESCE(SUM(pnl), 0) FROM ladders WHERE aligned_entry_utc >= ? AND "
                         f"aligned_entry_utc < ? AND {done}",
                         (max(start, since or start), start + 86_400, *report.FINISHED)).fetchone()
        fresh = None if since is None else con.execute(
            f"SELECT COUNT(*), COALESCE(SUM(pnl), 0) FROM ladders WHERE aligned_entry_utc >= ? AND {done}",
            (since, *report.FINISHED)).fetchone()
        chat_ids = [r[0] for r in con.execute("SELECT DISTINCT chat_id FROM signals_seen WHERE chat_id IS NOT NULL")]
    finally:
        con.close()
    counts = {s: sum(1 for x in active if x["status"] == s) for s in ACTIVE}
    return BotData(
        running=running, recent=recent_out, counts=counts, last_activity=last, heartbeat=hb,
        balance=None if b is None else {"value": b[0], "at": b[1]},
        today={"date": datetime.fromtimestamp(start, UTC).strftime("%Y-%m-%d"), "ladders": tl[0],
               "pnl": round(tl[1], 2)},
        chat_ids=chat_ids,
        since_epoch=None if fresh is None else {"started_at": since, "ladders": fresh[0], "pnl": round(fresh[1], 2)})


def newest_signal(path: str, chat_ids: list[str], scoped: bool = False) -> float | None:
    """When the recorder stored its newest signal from the channels the bot copies. `scoped` (dashboard mode): chat_ids
    are the channels switched on for the account, and none means no signal to wait for. Otherwise (file mode) they are
    the chats in the bot's signals_seen, and none means every chat. Raises sqlite3.Error when the copy has no
    recorder tables."""
    if scoped and not chat_ids:
        return None
    con = _connect(path)
    try:
        q = ("SELECT MAX(COALESCE(m.created_utc, m.date_utc)) FROM signals s JOIN messages m ON m.id = s.message_id")
        if chat_ids:
            return con.execute(q + f" WHERE s.chat_id IN ({_in(chat_ids)})", chat_ids).fetchone()[0]
        return con.execute(q).fetchone()[0]
    finally:
        con.close()


def stale_check(now: float, last_activity: float | None, newest_sig: float | None, stale_after_s: float) -> bool:
    """True when a signal the bot should have picked up has waited SIGNAL_GRACE_S or more and the bot has done
    nothing for stale_after_s. A quiet bot with no new signals is not stale: there is nothing to do."""
    if newest_sig is None:
        return False
    if last_activity is not None and newest_sig <= last_activity:
        return False
    quiet = math.inf if last_activity is None else now - last_activity
    return quiet >= stale_after_s and now - newest_sig >= SIGNAL_GRACE_S


def empty(stale_after_s: float, now: float | None = None) -> dict:
    """The /api/live body for an account whose bot has not written anything yet."""
    now = time.time() if now is None else now
    start = day_start(now)
    return {
        "generated_at": now,
        "status": {
            "last_activity_utc": None, "last_activity": None, "heartbeat_utc": None, "halted": False,
            "balance": None, "running": 0, "scheduled": 0,
            "today": {"date": datetime.fromtimestamp(start, UTC).strftime("%Y-%m-%d"), "ladders": 0, "pnl": 0.0},
            "newest_signal_utc": None, "signals_readable": False, "stale": False,
            "stale_after_min": stale_after_s / 60.0,
        },
        "running": [],
        "recent": [],
    }


def build(po_path: str, signals_path: str | None, halt: bool, stale_after_s: float, now: float | None = None,
          max_level: int = BOT_MAX_LEVEL, copied: list[str] | None = None, epoch: dict | None = None) -> dict:
    """The /api/live body minus the snapshot times. signals_path None (or unreadable) leaves the stale check off.
    `copied`: the account's enabled channels in dashboard mode (see data.copied_chats); None = file mode.
    `epoch`: the account's newest fresh start (app.stats.epochs.as_dict) or None."""
    now = time.time() if now is None else now
    bot = read_bot(po_path, now, max_level, since=epoch["started_at"] if epoch else None)
    if bot.since_epoch is not None:
        bot.since_epoch["label"] = epoch.get("label")
    sig, sig_ok = None, False
    if signals_path is not None:
        try:
            chats = bot.chat_ids if copied is None else copied
            sig, sig_ok = newest_signal(signals_path, chats, scoped=copied is not None), True
        except sqlite3.Error:
            sig_ok = False
    last_t, last_what = bot.last_activity if bot.last_activity else (None, None)
    return {
        "generated_at": now,
        "status": {
            "last_activity_utc": last_t, "last_activity": last_what, "heartbeat_utc": bot.heartbeat, "halted": halt,
            "balance": bot.balance, "running": bot.counts["running"], "scheduled": bot.counts["scheduled"],
            "today": bot.today, "newest_signal_utc": sig, "signals_readable": sig_ok,
            "stale": stale_check(now, last_t, sig, stale_after_s) if sig_ok else False,
            "stale_after_min": stale_after_s / 60.0,
            "since_epoch": bot.since_epoch,
        },
        "running": bot.running,
        "recent": bot.recent,
    }
