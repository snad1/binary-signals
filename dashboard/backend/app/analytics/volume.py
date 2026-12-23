"""Traded volume: the money the bot put on the table per day, ISO week or month, overall, per channel or per account.

Volume is the sum of the stakes of every order that went to Pocket Option (any order not `failed`: a refused order
opened nothing), over every Martingale level. A ladder counts in the period of its entry (`ladder_time`, the rule of
the P&L per day), so its volume, its P&L and its levels land in the same row even when its last level runs past
midnight. A ladder that never placed an order (cancelled or skipped before its first order) adds nothing. A ladder
counts for the channel that opened it, so the channel rows add up to the total. Return on volume = P&L / volume.
"""
import collections
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from ..summary import FINISHED, STOPPED, ladder_time

PERIODS = ("day", "week", "month")
GROUPS = ("total", "channel", "account")
NOT_PLACED = ("failed",)
COLUMNS = ("period", "group", "key", "label", "volume", "orders", "ladders", "won", "full_loss", "stopped", "pnl",
           "return_pct", "avg_ladder_volume", "max_ladder_volume", "biggest_stake", "deepest_level")


def period_key(t: float, zone: ZoneInfo | None, period: str) -> str:
    """'2026-12-23', '2026-W52' (ISO week, Monday first) or '2026-12', in the zone (None = UTC)."""
    d = datetime.fromtimestamp(t, UTC)
    if zone is not None:
        d = d.astimezone(zone)
    if period == "day":
        return d.strftime("%Y-%m-%d")
    if period == "week":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    return d.strftime("%Y-%m")


def _new() -> dict:
    return {"volume": 0.0, "orders": 0, "ladders": 0, "won": 0, "full_loss": 0, "stopped": 0, "pnl": 0.0,
            "max_ladder_volume": 0.0, "biggest_stake": 0.0, "deepest_level": None}


def _add(acc: dict, lad: dict, vol: float, n: int, top_stake: float, top_level: int | None) -> None:
    acc["volume"] += vol
    acc["orders"] += n
    acc["ladders"] += 1
    acc["pnl"] += lad["pnl"] or 0.0
    st = lad["status"]
    if st in FINISHED:
        acc["won" if st == "won" else "full_loss"] += 1
    elif st in STOPPED:
        acc["stopped"] += 1
    acc["max_ladder_volume"] = max(acc["max_ladder_volume"], vol)
    acc["biggest_stake"] = max(acc["biggest_stake"], top_stake)
    if top_level is not None and (acc["deepest_level"] is None or top_level > acc["deepest_level"]):
        acc["deepest_level"] = top_level


def _out(acc: dict, **extra) -> dict:
    vol = round(acc["volume"], 2)
    pnl = round(acc["pnl"], 2)
    return {**extra, "volume": vol, "orders": acc["orders"], "ladders": acc["ladders"], "won": acc["won"],
            "full_loss": acc["full_loss"], "stopped": acc["stopped"], "pnl": pnl,
            "return_pct": (pnl / vol) if vol else None,
            "avg_ladder_volume": round(vol / acc["ladders"], 2) if acc["ladders"] else None,
            "max_ladder_volume": round(acc["max_ladder_volume"], 2), "biggest_stake": round(acc["biggest_stake"], 2),
            "deepest_level": acc["deepest_level"]}


def volume(parts: list[tuple[int, tuple[list, list, list]]], start: float | None = None, end: float | None = None,
           tz: str = "UTC", period: str = "day", group: str = "total",
           labels: dict[int, str | None] | None = None) -> dict:
    """Rows per (period, group key), newest period first and the biggest volume first inside it, plus the totals of
    the whole range. `parts` are (account_id, (ladders, orders, signals)) as po_demo.report.load returns them. One
    pass over the ladders and one over the orders per account."""
    if period not in PERIODS or group not in GROUPS:
        raise ValueError("unknown period or group")
    zone = None if not tz or tz.upper() == "UTC" else ZoneInfo(tz)
    labels = labels or {}
    cells: dict[tuple[str, str], dict] = {}
    names: dict[str, str] = {}
    total = _new()
    keys: dict[int, str] = {}

    def pkey(t: float) -> str:
        """period_key memoised per 15 minutes: every zone offset is a multiple of 15 min, so the key cannot change
        inside one such slot, and 50k ladders cost a few thousand datetime conversions instead of 50k."""
        slot = int(t // 900)
        k = keys.get(slot)
        if k is None:
            k = keys[slot] = period_key(slot * 900, zone, period)
        return k
    for acc_id, (lad, ords, _sigs) in parts:
        keep: dict[int, dict] = {}
        for x in lad:
            t = ladder_time(x)
            if (start is not None or end is not None) and t is None:
                continue
            if (start is not None and t < start) or (end is not None and t >= end):
                continue
            keep[x["id"]] = x
        per: dict[int, list] = collections.defaultdict(lambda: [0.0, 0, 0.0, None])
        for o in ords:
            if o["ladder_id"] not in keep or o["status"] in NOT_PLACED or not o["stake"]:
                continue
            p = per[o["ladder_id"]]
            p[0] += o["stake"]
            p[1] += 1
            p[2] = max(p[2], o["stake"])
            if o["level"] is not None and (p[3] is None or o["level"] > p[3]):
                p[3] = o["level"]
        for lid, (vol, n, top_stake, top_level) in per.items():
            x = keep[lid]
            t = ladder_time(x)
            pk = pkey(t) if t is not None else "unknown"
            if group == "channel":
                key = x["channel"] or x["chat_id"] or "?"
                names[key] = key
            elif group == "account":
                key = str(acc_id)
                names[key] = labels.get(acc_id) or f"Account {acc_id}"
            else:
                key, names[""] = "", "All channels"
            _add(cells.setdefault((pk, key), _new()), x, vol, n, top_stake, top_level)
            _add(total, x, vol, n, top_stake, top_level)
    ordered = sorted(cells.items(), key=lambda kv: (-kv[1]["volume"], kv[0][1]))
    ordered.sort(key=lambda kv: kv[0][0], reverse=True)
    rows = [_out(acc, period=pk, group=group, key=key, label=names[key]) for (pk, key), acc in ordered]
    return {"rows": rows, "totals": _out(total, period="all", group=group, key="", label="Total"),
            "periods": len({pk for pk, _ in cells})}
