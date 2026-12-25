"""The analytics page's numbers for one PO account or several, from po_demo.report.load() rows.

Base figures come from app.summary.summarize, which calls po_demo.report's own helpers, so they equal the retired
07:00 report (po_demo.report.plain) for the same rows. On top: per-day P&L in the chosen time zone, the balance
curve with drawdown, skip reasons, stopped-early ladders with their notes, per-asset rows, and the first-entry
feature splits. Several accounts are merged with ladder and order ids made unique per account; the merged balance
is the sum of each account's own balance.
"""
import collections
import math
import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from po_demo import report

from ..summary import FINISHED, SETTLED, STOPPED, _first_entry, balance_of, filter_range, ladder_time, summarize
from . import features as fx

ID_STRIDE = 1_000_000_000
CURVE_MAX_POINTS = 1500
STOPPED_LIST_MAX = 100
TRADED_LADDER = (*FINISHED, *STOPPED, "running", "scheduled")
NOT_TRADED_SIGNAL = {"shared", "scheduled"}

SKIP_LABELS = {
    "late": "posted late (at or after its own entry time)",
    "no_equivalent": "asset not on Pocket Option",
    "unparsed": "could not be read",
    "low_payout": "payout under the minimum to start",
    "too_costly": "full ladder over the cost cap",
    "capped": "open exposure at the cap",
    "closed": "asset closed at entry",
    "paused": "bot paused",
    "stopping": "bot stopping",
    "daily_stop": "daily loss stop or profit target hit",
}
STOP_LABELS = {"aborted": "aborted (error or refusal)", "interrupted": "cut by a bot restart",
               "missed_restart": "entry passed while the bot was down",
               "cancelled_by_user": "cancelled by you before its first order",
               "stopped_by_user": "stopped by you (losses so far kept)"}


def _zone(tz: str | None) -> ZoneInfo | None:
    return None if not tz or tz.upper() == "UTC" else ZoneInfo(tz)


def _local(t: float, zone: ZoneInfo | None) -> datetime:
    d = datetime.fromtimestamp(t, UTC)
    return d if zone is None else d.astimezone(zone)


def merge_accounts(parts: list[tuple[int, tuple[list, list, list]]]) -> tuple[list, list, list]:
    """Rows of several accounts in one set: ids become account * 1e9 + id so ladders never collide, and every row
    keeps `account_id`."""
    ladders, orders, signals = [], [], []
    for acc, (lad, ords, sigs) in parts:
        base = int(acc) * ID_STRIDE
        for x in lad:
            ladders.append({**x, "id": base + x["id"], "account_id": acc})
        for o in ords:
            orders.append({**o, "id": base + o["id"], "ladder_id": base + o["ladder_id"], "account_id": acc})
        for s in sigs:
            lid = s.get("ladder_id")
            signals.append({**s, "ladder_id": None if lid is None else base + lid, "account_id": acc})
    ladders.sort(key=lambda x: (ladder_time(x) or 0, x["id"]))
    orders.sort(key=lambda o: (o["open_utc"] or 0, o["id"]))
    signals.sort(key=lambda s: (s.get("seen_utc") or 0, s["signal_id"]))
    return ladders, orders, signals


def per_day(ladders: list[dict], zone: ZoneInfo | None) -> list[dict]:
    """P&L per calendar day of the aligned entry, the report's rule (finished or with a P&L), in the chosen zone."""
    days: dict[str, list] = collections.defaultdict(lambda: [0, 0.0])
    for x in ladders:
        if x["aligned_entry_utc"] and (x["status"] in FINISHED or x["pnl"]):
            d = _local(x["aligned_entry_utc"], zone).strftime("%Y-%m-%d")
            days[d][0] += 1
            days[d][1] += x["pnl"] or 0.0
    return [{"date": d, "ladders": n, "pnl": round(p, 2)} for d, (n, p) in sorted(days.items())]


def balance_curve(settled: list[dict], start_balance: float | None, thin: bool = True) -> list[dict]:
    """Balance after every settled order in close order (the report's drawdown order), with the running peak, so
    the gap between them is the drawdown. Thinned to at most CURVE_MAX_POINTS, always keeping each bucket's low."""
    base = start_balance or 0.0
    eq = peak = 0.0
    pts = []
    for o in sorted(settled, key=lambda o: (o["close_utc"] or o["open_utc"] or 0, o["id"])):
        eq += o["pnl"] or 0.0
        peak = max(peak, eq)
        pts.append({"t": o["close_utc"] or o["open_utc"], "balance": round(base + eq, 2),
                    "peak": round(base + peak, 2), "drawdown": round(peak - eq, 2)})
    if not thin or len(pts) <= CURVE_MAX_POINTS:
        return pts
    size = -(-len(pts) // (CURVE_MAX_POINTS // 2))
    out = []
    for i in range(0, len(pts), size):
        chunk = range(i, min(i + size, len(pts)))
        low = min(chunk, key=lambda j: pts[j]["balance"])
        out.extend(pts[j] for j in sorted({low, chunk[-1]}))
    return out


def skip_reasons(ladders: list[dict], signals: list[dict]) -> list[dict]:
    """Signals the bot saw but never traded, by reason: signal-level (late, not on PO, ...) and ladders that ended
    before their first order (low payout, cost cap, paused, daily stop, ...)."""
    counts: collections.Counter = collections.Counter()
    for s in signals:
        if s["status"] not in NOT_TRADED_SIGNAL:
            counts[("signal", s["status"] or "unknown")] += 1
    for x in ladders:
        if x["status"] not in TRADED_LADDER:
            counts[("ladder", x["status"] or "unknown")] += 1
    return [{"reason": r, "label": SKIP_LABELS.get(r, r.replace("_", " ")), "stage": stage, "count": n}
            for (stage, r), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def stopped_early(ladders: list[dict]) -> dict:
    stopped = [x for x in ladders if x["status"] in STOPPED]
    by = collections.Counter(x["status"] for x in stopped)
    rows = [{"ladder_id": x["id"] % ID_STRIDE, "account_id": x.get("account_id"), "time": ladder_time(x),
             "asset": x["asset"], "channel": x["channel"], "status": x["status"], "level": x["final_level"],
             "pnl": round(x["pnl"] or 0.0, 2), "note": x["note"]} for x in stopped[-STOPPED_LIST_MAX:]]
    return {"count": len(stopped), "pnl": round(sum(x["pnl"] or 0.0 for x in stopped), 2),
            "by_reason": [{"reason": r, "label": STOP_LABELS.get(r, r), "count": n} for r, n in by.most_common()],
            "ladders": rows}


def per_asset(ladders: list[dict], orders: list[dict], signals: list[dict]) -> list[dict]:
    """One row per Pocket Option asset traded plus its skipped signals. One pass over the rows with the
    definitions of report.group_stats (a test checks them against it), because calling it per asset re-sorts every
    order for risk and drawdown, which the table does not show."""
    lad_asset = {}
    acc: dict[str, dict] = {}

    def row(a: str) -> dict:
        return acc.setdefault(a, {"ladders": 0, "finished": 0, "won": 0, "full_loss": 0, "pnl": 0.0, "top": None,
                                  "l0_k": 0, "l0_n": 0, "pcts": [], "skipped": 0})

    for x in ladders:
        a = x["asset"] or "?"
        lad_asset[x["id"]] = a
        r = row(a)
        r["ladders"] += 1
        r["pnl"] += x["pnl"] or 0.0
        if x["status"] in FINISHED:
            r["finished"] += 1
            r["won" if x["status"] == "won" else "full_loss"] += 1
    for o in orders:
        a = lad_asset.get(o["ladder_id"])
        if a is None or o["result"] not in SETTLED:
            continue
        r = acc[a]
        if r["top"] is None or o["level"] > r["top"]:
            r["top"] = o["level"]
        if o["level"] == 0 and o["result"] in ("win", "loss"):
            r["l0_n"] += 1
            r["l0_k"] += o["result"] == "win"
            if o["payout_pct"]:
                r["pcts"].append(o["payout_pct"])
    for s in signals:
        if s["ladder_id"] is None and s["status"] not in NOT_TRADED_SIGNAL:
            row(s.get("po_asset") or s.get("asset") or "?")["skipped"] += 1
    out = []
    for a, r in acc.items():
        st = {"l0_k": r["l0_k"], "l0_n": r["l0_n"],
              "ratio": math.fsum(r["pcts"]) / len(r["pcts"]) / 100.0 if r["pcts"] else None}
        out.append({"asset": a, "asset_class": fx.asset_class(a), "ladders": r["ladders"], "finished": r["finished"],
                    "won": r["won"], "full_loss": r["full_loss"], "pnl": round(r["pnl"], 2), "deepest_level": r["top"],
                    "first_entry": _first_entry(st), "skipped": r["skipped"]})
    out.sort(key=lambda r: (-r["pnl"], r["asset"]))
    return out


def first_entries(ladders: list[dict], orders: list[dict], signals: list[dict], accuracy: dict[int, int]) -> list[dict]:
    """Every settled first order (level 0, win or loss: the report's first-entry definition) with the features of
    its ladder and signal(s). A ladder shared by several channels lists each of them; `chan_rev` says per channel
    whether that channel's signal was reversed (rows from before Reverse count as not reversed)."""
    by_id = {x["id"]: x for x in ladders}
    chans = collections.defaultdict(list)
    for s in signals:
        if s["ladder_id"] in by_id:
            chans[s["ladder_id"]].append((s["channel"] or s["chat_id"] or "?", bool(s.get("reversed"))))
    out = []
    for o in orders:
        if o["level"] != 0 or o["result"] not in ("win", "loss"):
            continue
        x = by_id.get(o["ladder_id"])
        if x is None:
            continue
        seen, entry = x.get("seen_utc"), x.get("aligned_entry_utc")
        rev = bool(x.get("reversed"))
        chan_rev = dict(chans.get(x["id"]) or [(x["channel"] or x["chat_id"] or "?", rev)])
        out.append({"win": o["result"] == "win", "payout": o["payout_pct"], "t": o["open_utc"] or entry,
                    "direction": (x["direction"] or "?").upper(), "asset": x["asset"],
                    "channels": sorted(chan_rev), "reversed": rev, "chan_rev": chan_rev,
                    "accuracy": accuracy.get(x["signal_id"]) if x.get("signal_id") is not None else None,
                    "lead_s": (entry - seen) if entry is not None and seen is not None else None})
    return out


REVERSE_GROUPS = (("normal", "As posted", False), ("reversed", "Reversed", True))
INSTANT_GROUPS = (("scheduled", "At the entry time", False), ("instant", "Instant entry", True))


def reverse_split(ladders: list[dict], orders: list[dict]) -> list[dict]:
    """Ladders traded as posted vs reversed (see flag_split)."""
    return flag_split(ladders, orders, "reversed", REVERSE_GROUPS)


def instant_split(ladders: list[dict], orders: list[dict]) -> list[dict]:
    """Ladders whose first order waited for the entry time vs went in as soon as the signal was seen (Instant entry;
    rows from before the switch count as scheduled), with the average seconds from the scheduled time to the
    placement of the first order."""
    out = flag_split(ladders, orders, "instant", INSTANT_GROUPS)
    delays: dict[bool, list[float]] = {False: [], True: []}
    for x in ladders:
        if x.get("schedule_to_place_s") is not None:
            delays[bool(x.get("instant"))].append(x["schedule_to_place_s"])
    for row, (_, _, want) in zip(out, INSTANT_GROUPS, strict=True):
        d = delays[want]
        row["avg_schedule_to_place_s"] = round(math.fsum(d) / len(d), 1) if d else None
    return out


def flag_split(ladders: list[dict], orders: list[dict], flag: str,
               groups: tuple[tuple[str, str, bool], ...]) -> list[dict]:
    """Ladders split by a 0/1 ladder column (`reversed`, `instant`): ladders, won, full losses, P&L and the
    first-entry win rate with its 95% range and break-even at its average payout. One pass with the definitions of
    report.group_stats (a test checks them against it), because calling it per group also sorts every order for
    risk and drawdown."""
    acc = {want: {"ladders": 0, "finished": 0, "won": 0, "full_loss": 0, "pnl": 0.0, "l0_k": 0, "l0_n": 0, "pcts": []}
           for _, _, want in groups}
    rev_of = {}
    for x in ladders:
        rev = rev_of[x["id"]] = bool(x.get(flag))
        r = acc[rev]
        r["ladders"] += 1
        r["pnl"] += x["pnl"] or 0.0
        if x["status"] in FINISHED:
            r["finished"] += 1
            r["won" if x["status"] == "won" else "full_loss"] += 1
    for o in orders:
        rev = rev_of.get(o["ladder_id"])
        if rev is None or o["level"] != 0 or o["result"] not in ("win", "loss"):
            continue
        r = acc[rev]
        r["l0_n"] += 1
        r["l0_k"] += o["result"] == "win"
        if o["payout_pct"]:
            r["pcts"].append(o["payout_pct"])
    out = []
    for key, label, want in groups:
        r = acc[want]
        st = {"l0_k": r["l0_k"], "l0_n": r["l0_n"],
              "ratio": math.fsum(r["pcts"]) / len(r["pcts"]) / 100.0 if r["pcts"] else None}
        out.append({"key": key, "label": label, "ladders": r["ladders"], "finished": r["finished"], "won": r["won"],
                    "full_loss": r["full_loss"], "pnl": round(r["pnl"], 2), "first_entry": _first_entry(st)})
    return out


def shadow_opposite(entries: list[dict]) -> list[dict]:
    """Per channel (and all channels), the first-entry win rate of following the signal as posted vs trading the
    opposite, from the recorded first entries only (no extra trades). A first entry traded as posted that won is a
    win as posted and a loss for the opposite; a reversed one is judged the other way round. Ties are not first
    entries (the report's definition), so they count on neither side. Rows with at least one entry only."""
    groups: dict[str, list] = collections.defaultdict(lambda: [0, 0, 0, []])

    def add(key: str, win_as_posted: bool, rev: bool, payout: float | None) -> None:
        g = groups[key]
        g[0] += 1
        g[1] += win_as_posted
        g[2] += rev
        if payout:
            g[3].append(payout)

    for e in entries:
        add("", e["win"] != e["reversed"], e["reversed"], e["payout"])
        for ch, rev in e["chan_rev"].items():
            add(ch, e["win"] != rev, rev, e["payout"])
    keys = ([""] if "" in groups else []) + sorted((k for k in groups if k), key=lambda k: (-groups[k][0], k))
    rows = []
    for k in keys:
        n, k_posted, n_rev, pcts = groups[k]
        rows.append({"channel": k or "All channels", "all": not k, "n": n, "reversed_n": n_rev,
                     "as_posted": fx.rate_row("as_posted", "As posted", k_posted, n, pcts),
                     "opposite": fx.rate_row("opposite", "Opposite", n - k_posted, n, pcts)})
    return rows


def feature_tables(entries: list[dict], zone: ZoneInfo | None) -> list[dict]:
    """First-entry win rate split by each feature. Rows keep a fixed order (buckets, hours, weekdays) and only
    splits with at least one entry are listed."""
    def table(key: str, title: str, keyfn, order: list[str] | None = None) -> dict:
        groups: dict[str, list[dict]] = collections.defaultdict(list)
        for e in entries:
            for k in keyfn(e):
                groups[k].append(e)
        keys = [k for k in order if k in groups] if order else sorted(groups, key=lambda k: (-len(groups[k]), k))
        if order:
            keys += sorted(k for k in groups if k not in order)
        rows = [fx.rate_row(k, k, sum(e["win"] for e in groups[k]), len(groups[k]),
                            [e["payout"] for e in groups[k] if e["payout"]]) for k in keys]
        return {"key": key, "title": title, "rows": rows}

    hours = [f"{h:02d}" for h in range(24)]
    for e in entries:
        e["local"] = _local(e["t"], zone) if e["t"] else None
    return [
        table("payout", "Payout at entry", lambda e: [fx.bucket(e["payout"], fx.PAYOUT_BUCKETS)],
              fx.bucket_order(fx.PAYOUT_BUCKETS) + ["unknown"]),
        table("hour", "Hour of day", lambda e: [f"{e['local'].hour:02d}"] if e["local"] else ["unknown"], hours),
        table("weekday", "Weekday", lambda e: [fx.WEEKDAYS[e["local"].weekday()]] if e["local"] else ["unknown"],
              list(fx.WEEKDAYS)),
        table("direction", "Direction", lambda e: [e["direction"]], ["CALL", "PUT"]),
        table("asset_class", "Asset class", lambda e: [fx.ASSET_CLASSES[fx.asset_class(e["asset"])]],
              list(fx.ASSET_CLASSES.values())),
        table("channel", "Channel", lambda e: e["channels"]),
        table("accuracy", "Signal's own accuracy claim", lambda e: [fx.bucket(e["accuracy"], fx.ACCURACY_BUCKETS,
                                                                             "no claim")],
              fx.bucket_order(fx.ACCURACY_BUCKETS) + ["no claim"]),
        table("lead", "Lead time (seen to entry)", lambda e: [fx.bucket(e["lead_s"], fx.LEAD_BUCKETS)],
              fx.bucket_order(fx.LEAD_BUCKETS) + ["unknown"]),
    ]


def analytics(ladders: list[dict], orders: list[dict], signals: list[dict], start: float | None = None,
              end: float | None = None, now: float | None = None, tz: str = "UTC",
              accuracy: dict[int, int] | None = None, balances: list[dict] | None = None,
              halted: bool = False, data_as_of: float | None = None) -> dict:
    """Everything the Analytics page shows for one row set (one account, or several merged). `balances`, when
    given, are per-account balance dicts to add up instead of reading one balance from the merged orders."""
    now = now or time.time()
    zone = _zone(tz)
    lad, ords, sigs = filter_range(ladders, orders, signals, start, end)
    base = summarize(lad, ords, sigs, None, None, now=now, halted=halted, data_as_of=data_as_of)
    base["range"] = {"start": start, "end": end}
    if balances is not None:
        base["balance"] = sum_balances(balances)
    base["per_day"] = per_day(lad, zone)
    settled = [o for o in ords if o["result"] in SETTLED]
    entries = first_entries(lad, ords, sigs, accuracy or {})
    return {
        "summary": base,
        "tz": tz or "UTC",
        "balance_curve": balance_curve(settled, base["balance"]["start"]),
        "skips": skip_reasons(lad, sigs),
        "stopped": stopped_early(lad),
        "assets": per_asset(lad, ords, sigs),
        "features": feature_tables(entries, zone),
        "first_entries": len(entries),
        "reverse": {"groups": reverse_split(lad, ords), "shadow": shadow_opposite(entries)},
        "instant": {"groups": instant_split(lad, ords)},
    }


def analytics_for_accounts(parts: list[tuple[int, tuple[list, list, list]]], start: float | None = None,
                           end: float | None = None, now: float | None = None, tz: str = "UTC",
                           accuracy: dict[int, int] | None = None, data_as_of: float | None = None,
                           halted: bool = False) -> dict:
    """The all-accounts total: every account's rows merged, balances added up, plus one row per account."""
    now = now or time.time()
    rows, balances = [], []
    for acc, (lad, ords, sigs) in parts:
        flad, fords, fsigs = filter_range(lad, ords, sigs, start, end)
        bal = balance_of(fords)
        balances.append(bal)
        st = report.group_stats(flad, fords, fsigs, now)
        rows.append({"account_id": acc, "balance": bal, "ladders": st["ladders"], "finished": st["finished"],
                     "won": st["lad_status"].get("won", 0), "full_loss": st["full_loss"], "pnl": st["pnl"],
                     "first_entry": _first_entry(st)})
    ladders, orders, signals = merge_accounts(parts)
    out = analytics(ladders, orders, signals, start, end, now=now, tz=tz, accuracy=accuracy, balances=balances,
                    halted=halted, data_as_of=data_as_of)
    out["accounts"] = rows
    return out


def sum_balances(parts: list[dict]) -> dict:
    """Several accounts' balance dicts (summary.balance_of) added up."""
    known = [b for b in parts if b["start"] is not None]
    start = round(sum(b["start"] for b in known), 2) if known else None
    pnl = round(sum(b["pnl"] for b in parts), 2)
    end = round(sum(b["end"] for b in known), 2) if known else None
    return {"start": start, "end": end, "pnl": pnl, "pnl_pct": (pnl / start) if start else None}
