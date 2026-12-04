"""Per-channel CLAIMED results (what each channel itself posts), built from the signals table.

One sequence = one signal (deduped per channel). Its claimed level:
  0..N  channel posted 'WIN' at Martingale level N (0 = first entry / direct win)
  'G'   channel posted 'WIN WITH GALE' without saying which level (>= 1)
  'L'   channel posted a LOSS (lost every level it uses)
  'C'   cancelled / refund / tie (excluded from rates)
  'X'   no result posted at all (most channels never post losses -> treat as a full loss)
Signals whose last Martingale level has not finished yet (+30 min grace) and have no result are skipped.
These are the channels' own claims on mostly broker-made OTC prices: unverifiable.
"""
import datetime as dt
import json
import math
import re
import time
from collections import Counter, defaultdict

from .parser import _tz_offset_s
from .store import channels, label_map

PAYOUT = 0.85
DERIV_FX = {
    "frxAUDCAD", "frxAUDCHF", "frxAUDJPY", "frxAUDNZD", "frxAUDUSD", "frxEURAUD", "frxEURCAD",
    "frxEURCHF", "frxEURGBP", "frxEURJPY", "frxEURNZD", "frxEURUSD", "frxGBPAUD", "frxGBPCAD",
    "frxGBPCHF", "frxGBPJPY", "frxGBPNZD", "frxGBPUSD", "frxNZDJPY", "frxNZDUSD", "frxUSDCAD",
    "frxUSDCHF", "frxUSDJPY", "frxUSDMXN", "frxUSDPLN",
}
try:  # keep in sync with the Deriv bot's own list when it is installed (loaded by path, no sys.path change)
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("_deriv_mapping", "/opt/deriv-demo/dd/mapping.py")
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    DERIV_FX = set(_mod.DERIV_FX)
except Exception:
    pass


def to_deriv(asset):
    s = re.sub(r"[^A-Z]", "", re.sub(r"\bOTC\b", "", str(asset or "").upper()))
    return ("frx" + s) if len(s) == 6 and ("frx" + s) in DERIV_FX else None


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def mg_stakes(levels, payout=PAYOUT):
    """Unit stakes for levels 0..levels, each recovering previous losses + 1 unit*payout."""
    s, lost = [], 0.0
    for _ in range(levels + 1):
        x = (lost + payout) / payout
        s.append(x)
        lost += x
    return s


def full_loss(levels, payout=PAYOUT):
    return sum(mg_stakes(levels, payout))


def break_even_seq(levels, payout=PAYOUT):
    """Share of sequences that must be won (at any level) to break even with Martingale to `levels`."""
    f = full_loss(levels, payout)
    return f / (f + payout)


def level_of(s):
    c = s["claimed"]
    if c == "WIN":
        return s["claimed_step"] if s["claimed_step"] is not None else "G"
    if c == "LOSS":
        return "L"
    if c in ("CANCEL", "TIE"):
        return "C"
    return "X"


def pick_channels(con, cfg, want=None):
    """[(chat_id, label, chan cfg)] in config order (+ any extra chat_ids in the DB). want = id/label filter."""
    lm = label_map(con, cfg)
    out, seen = [], set()
    for c in channels(cfg):
        if c["chat_id"]:
            out.append((c["chat_id"], c["label"], c))
            seen.add(c["chat_id"])
    for (cid,) in con.execute("SELECT DISTINCT chat_id FROM signals"):
        if str(cid) not in seen:
            out.append((str(cid), lm.get(str(cid), str(cid)), {"tz": "UTC+0", "max_mg": 3, "expiry_s": 300}))
    if want:
        w = str(want).lower().lstrip("-")
        w = w[3:] if w.startswith("100") and w[3:].isdigit() and len(w) > 10 else w
        out = [x for x in out if w == x[0] or w in x[1].lower()]
    return out


def load(con, chat_id, chan, days, now=None, until=None, since=None):
    """-> (sequences, info). sequence = dict(entry, day, level, asset, otc, mappable, late).
    `since`/`until` (epochs, until exclusive) set the window instead of the last `days` up to now; the dashboard
    uses them for its date ranges."""
    now = int(now or time.time())
    since = now - days * 86400 if since is None else since
    off = _tz_offset_s(chan.get("tz", "UTC+0"), {}) or 0
    max_mg = int(chan.get("max_mg", 3))
    exp = int(chan.get("expiry_s", 300))
    sql = ("SELECT s.*, m.date_utc AS posted FROM signals s LEFT JOIN messages m ON m.id=s.message_id "
           "WHERE s.chat_id=? AND s.entry_utc>=?")
    args = [str(chat_id), since]
    if until is not None:
        sql += " AND s.entry_utc<?"
        args.append(until)
    rows = con.execute(sql + " ORDER BY s.entry_utc, s.msg_id, s.idx", args).fetchall()
    seqs, pending = [], 0
    for r in rows:
        r = dict(r)
        lv = level_of(r)
        mg = json.loads(r["mg_entries"] or "[]")
        last_end = max([r["entry_utc"]] + mg) + int(r["expiry_s"] or exp)
        if lv == "X" and now < last_end + 1800:
            pending += 1
            continue
        flags = json.loads(r["flags"] or "[]")
        seqs.append({
            "entry": r["entry_utc"], "day": dt.datetime.fromtimestamp(r["entry_utc"] + off, dt.timezone.utc).date(),
            "level": lv, "asset": r["asset_raw"] or r["asset"], "otc": r["source"] == "otc",
            "mappable": to_deriv(r["asset_raw"] or r["asset"]) is not None,
            "late": "posted_after_entry" in flags, "msg_id": r["msg_id"],
        })
    first = con.execute("SELECT MIN(date_utc) FROM messages WHERE chat_id=?", (str(chat_id),)).fetchone()[0]
    end = now if until is None else min(now, until)
    span = (end - max(since, first or now)) / 86400.0
    return seqs, {"pending": pending, "span_days": max(span, 1e-9), "max_mg": max_mg, "off": off}


def stats(seqs, info):
    n_all = len(seqs)
    dec = [s for s in seqs if s["level"] != "C"]
    n = len(dec)
    lv = Counter(s["level"] for s in seqs)
    w0 = lv.get(0, 0)
    lo, hi = wilson(w0, n)
    won = sum(1 for s in dec if s["level"] not in ("L", "X"))
    slo, shi = wilson(won, n)
    return {
        "n": n_all, "dec": n, "per_day": n_all / info["span_days"], "span": info["span_days"],
        "otc": sum(s["otc"] for s in seqs) / n_all if n_all else 0.0,
        "map": sum(s["mappable"] for s in seqs) / n_all if n_all else 0.0,
        "late": sum(s["late"] for s in seqs) / n_all if n_all else 0.0,
        "w0": w0, "p0": w0 / n if n else 0.0, "ci0": (lo, hi),
        "won": won, "ps": won / n if n else 0.0, "cis": (slo, shi),
        "lv": lv, "X": lv.get("X", 0), "L": lv.get("L", 0), "C": lv.get("C", 0), "G": lv.get("G", 0),
        "pending": info["pending"], "max_mg": info["max_mg"],
    }


def after_first_loss(seqs, k=1, full=True):
    """Snad's rule: per day, after the first (full) loss, take the next k signals. -> (won, taken)."""
    is_loss = (lambda l: l in ("X", "L")) if full else (lambda l: l != 0)
    days = defaultdict(list)
    for s in seqs:
        if s["level"] != "C":
            days[s["day"]].append(s["level"])
    t = w = 0
    for ls in days.values():
        i = next((j for j, l in enumerate(ls) if is_loss(l)), None)
        if i is None:
            continue
        for l in ls[i + 1:i + 1 + k]:
            t += 1
            w += not is_loss(l)
    return w, t


def level_str(st):
    m = st["max_mg"]
    keys = list(range(0, max([m] + [k for k in st["lv"] if isinstance(k, int)]) + 1)) + ["G", "L", "X", "C"]
    return " ".join(f"{k}:{st['lv'].get(k, 0)}" for k in keys if isinstance(k, int) or st["lv"].get(k, 0))


def levels_4_7_text(st, compact=False):
    """What adding Martingale levels beyond the channel's own maximum would mean (units, payout 85%)."""
    m = st["max_mg"]
    fail = st["X"] + st["L"]
    parts = []
    for L in sorted({m, 4, 7}):
        parts.append(f"L{L}: lose {full_loss(L):.0f}u, need {break_even_seq(L):.1%}")
    s = (f"MG ladder (1u base): " + "; ".join(parts) + " sequences won to break even. "
         f"Claimed {st['ps']:.1%} (95% {st['cis'][0]:.0%}-{st['cis'][1]:.0%}). ")
    if compact:
        return s + f"{fail} seq. lost/unposted after L{m}: levels {m + 1}-7 are never shown, so unknowable."
    return s + (f"{fail} sequence(s) lost or had no result after the channel's level {m}; whether levels "
                f"{m + 1}-7 would have rescued them cannot be known from claims (Deriv mirror measures it on real FX). "
                f"Each one still lost at level 7 costs {full_loss(7):.0f}u = {full_loss(7) / PAYOUT:.0f} winning sequences.")


def section(label, st, compact=False, seqs=None):
    if compact:
        L = [f"📡 {label}: {st['per_day']:.1f}/day ({st['n']}) | OTC {st['otc']:.0%} | Deriv {st['map']:.0%}"
             + (f" | late {st['late']:.0%}" if st["late"] >= 0.05 else "")]
        if not st["dec"]:
            return L + ["  no finished signals yet"]
        m = st["max_mg"]
        L.append(f"  1st entry {st['p0']:.1%} ({st['ci0'][0]:.0%}-{st['ci0'][1]:.0%}) | lv {level_str(st)}")
        rule = ""
        if seqs is not None:
            w, t = after_first_loss(seqs)
            rule = f" | after 1st full loss next: {w}/{t}"
        L.append(f"  seq won {st['ps']:.1%} vs need L{m} {break_even_seq(m):.1%}, L7 {break_even_seq(7):.1%}"
                 f" (L7 loss {full_loss(7):.0f}u) | unposted {st['X']}{rule}")
        return L
    L = [f"📡 {label}: {st['n']} signals / {st['span']:.1f} d = {st['per_day']:.1f}/day | OTC {st['otc']:.0%} | "
         f"Deriv-mappable {st['map']:.0%}" + (f" | posted after entry {st['late']:.0%}" if st["late"] >= 0.05 else "")]
    if not st["dec"]:
        L.append("  no finished signals yet")
        return L
    L.append(f"  claimed 1st-entry win {st['w0']}/{st['dec']} = {st['p0']:.1%} (95% {st['ci0'][0]:.0%}-{st['ci0'][1]:.0%}),"
             f" break-even 54.1%")
    L.append(f"  levels {level_str(st)}  (G=won at unstated gale, L=loss posted, X=no result posted"
             + (", C=cancelled" if st["C"] else "") + ")")
    if not compact:
        L.append(f"  no result posted: {st['X']} | losses posted: {st['L']} | not finished yet: {st['pending']}")
    L.append("  " + levels_4_7_text(st, compact))
    return L


def per_day_levels(seqs):
    days = defaultdict(list)
    for s in seqs:
        days[s["day"]].append(s["level"])
    return days


def code(l):
    return {"X": "X", "L": "L", "G": "G", "C": "C"}.get(l, str(l))
