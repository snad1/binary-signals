"""Summary numbers for a time range, with the same definitions as the 07:00 report (po_demo.report.plain).

The stats helpers are imported from po_demo.report, not copied, so the dashboard and the Telegram report can not
drift apart. Range rule: a ladder belongs to the range of its aligned entry time (created time if it never got
one); its orders and the signals that opened it follow it. A signal without a ladder (late, not on PO) counts at
the time it was seen.
"""
import collections
import time
from collections.abc import Iterable
from datetime import UTC, datetime

from po_demo import mg, report

FINISHED = report.FINISHED
STOPPED = ("aborted", "interrupted", "missed_restart")
SETTLED = ("win", "loss", "tie")

Row = dict


def ladder_time(x: Row) -> float | None:
    return x.get("aligned_entry_utc") or x.get("created_utc") or x.get("seen_utc")


def _signal_time(s: Row, ladders_by_id: dict) -> float | None:
    lad = ladders_by_id.get(s.get("ladder_id"))
    if lad is not None:
        return ladder_time(lad)
    return s.get("seen_utc") or s.get("aligned_entry_utc") or s.get("channel_entry_utc")


def filter_range(ladders: list[Row], orders: list[Row], signals: list[Row], start: float | None,
                 end: float | None) -> tuple[list[Row], list[Row], list[Row]]:
    """Rows inside [start, end). No bounds means everything, including rows with no time."""
    if start is None and end is None:
        return ladders, orders, signals

    def inside(t: float | None) -> bool:
        return t is not None and (start is None or t >= start) and (end is None or t < end)

    by_id = {x["id"]: x for x in ladders}
    lad = [x for x in ladders if inside(ladder_time(x))]
    keep = {x["id"] for x in lad}
    return (lad, [o for o in orders if o["ladder_id"] in keep],
            [s for s in signals if inside(_signal_time(s, by_id))])


def _first_entry(st: dict) -> dict:
    k, n = st["l0_k"], st["l0_n"]
    if not n:
        return {"wins": 0, "n": 0, "rate": None, "ci_low": None, "ci_high": None, "break_even": None, "verdict": None}
    p, lo, hi = mg.wilson(k, n)
    be = mg.break_even(st["ratio"]) if st["ratio"] else None
    verdict = None
    if be is not None:
        verdict = "above" if lo > be else ("below" if hi < be else "not_significant")
    return {"wins": k, "n": n, "rate": p, "ci_low": lo, "ci_high": hi, "break_even": be, "verdict": verdict}


def _level_label(lv: int) -> str:
    return "direct" if lv == 0 else f"MG{lv}"


def _channels(ladders: list[Row], orders: list[Row], signals: list[Row], now: float) -> Iterable[dict]:
    by_id = {x["id"]: x for x in ladders}
    orders_by = collections.defaultdict(list)
    for o in orders:
        orders_by[o["ladder_id"]].append(o)
    chans: dict[str, list[Row]] = collections.OrderedDict()
    for s in signals:
        chans.setdefault(s["channel"] or s["chat_id"] or "?", []).append(s)
    for name, sigs in chans.items():
        lids = sorted({s["ladder_id"] for s in sigs if s["ladder_id"] is not None and s["ladder_id"] in by_id})
        st = report.group_stats([by_id[i] for i in lids], [o for i in lids for o in orders_by[i]], sigs, now)
        dtop, _ = report._deepest(st)
        yield {
            "name": name, "signals": st["signals"], "ladders": st["ladders"], "finished": st["finished"],
            "won": st["lad_status"].get("won", 0), "full_loss": st["full_loss"], "pnl": st["pnl"],
            "deepest_level": dtop, "first_entry": _first_entry(st),
            "skipped_late": st["sig_status"].get("late", 0),
            "skipped_no_equivalent": st["sig_status"].get("no_equivalent", 0),
        }


def balance_of(orders: list[Row]) -> dict:
    """Start balance = the first order's balance_before; end = start + P&L of the settled orders (the report's)."""
    settled = [o for o in orders if o["result"] in SETTLED]
    first = next((o["balance_before"] for o in orders if o["balance_before"] is not None), None)
    pnl_orders = round(sum(o["pnl"] or 0.0 for o in settled), 2)
    return {"start": first, "end": round(first + pnl_orders, 2) if first is not None else None,
            "pnl": pnl_orders, "pnl_pct": (pnl_orders / first) if first else None}


def summarize(ladders: list[Row], orders: list[Row], signals: list[Row], start: float | None = None,
              end: float | None = None, now: float | None = None, halted: bool = False,
              data_as_of: float | None = None) -> dict:
    """Summary dict matching schemas.Summary. Inputs are po_demo.report.load() rows, all time; this filters."""
    now = now or time.time()
    ladders, orders, signals = filter_range(ladders, orders, signals, start, end)
    settled = [o for o in orders if o["result"] in SETTLED]
    total = report.group_stats(ladders, orders, signals, now)
    balance = balance_of(orders)

    days: dict[str, list] = collections.defaultdict(lambda: [0, 0.0])
    for x in ladders:
        if x["aligned_entry_utc"] and (x["status"] in FINISHED or x["pnl"]):
            d = datetime.fromtimestamp(x["aligned_entry_utc"], UTC).strftime("%Y-%m-%d")
            days[d][0] += 1
            days[d][1] += x["pnl"] or 0.0
    per_day = [{"date": d, "ladders": n, "pnl": round(p, 2)} for d, (n, p) in sorted(days.items())]

    ls = total["lad_status"]
    stopped = [x for x in ladders if x["status"] in STOPPED]
    top, n_top = report._deepest(total)
    per_ladder: dict[int, float] = collections.defaultdict(float)
    for o in settled:
        per_ladder[o["ladder_id"]] += o["stake"] or 0.0

    return {
        "range": {"start": start, "end": end},
        "generated_at": now,
        "data_as_of": data_as_of,
        "halted": halted,
        "balance": balance,
        "per_day": per_day,
        "ladders": {
            "total": total["ladders"], "finished": total["finished"], "won": ls.get("won", 0),
            "full_loss": total["full_loss"], "stopped_early": len(stopped),
            "stopped_early_pnl": round(sum(x["pnl"] or 0.0 for x in stopped), 2), "pnl": total["pnl"],
            "by_status": dict(ls),
        },
        "wins_per_level": [{"level": lv, "label": _level_label(lv), "count": n}
                           for lv, n in sorted((k, v) for k, v in total["won_at"].items() if k is not None)],
        "per_level": [{"level": lv, "win": c["win"], "loss": c["loss"], "tie": c["tie"]}
                      for lv, c in sorted(total["per_level"].items())],
        "deepest": {"level": top, "count": n_top},
        "biggest_stake": round(max(o["stake"] or 0.0 for o in settled), 2) if settled else None,
        "most_in_one_ladder": round(max(per_ladder.values()), 2) if per_ladder else None,
        "biggest_drop": total["dd"],
        "peak_at_risk": total["risk"],
        "first_entry": _first_entry(total),
        "signals": total["signals"],
        "channels": list(_channels(ladders, orders, signals, now)),
    }
