"""Binary-options signal / result parser.

parse_message(text, msg_date_utc, cfg) -> dict:
  {"kind": "signal"|"result"|"summary"|"other"|"unparsed", "signals": [..], "result": {..}|None, "note": str}
Each signal: asset_raw, asset, otc, direction (CALL|PUT), expiry_s, entry_utc, tz, mg_entries [utc..], flags [..]
Result: {"claim": "WIN"|"LOSS"|"TIE", "step": int|None, "asset": canonical|None}

Raw text is always stored by the caller; this module never drops anything.
"""
import calendar
import re
import time

CCY = {"EUR", "USD", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF", "XAU", "XAG", "BTC", "ETH",
       "USDT", "SOL", "BNB", "XRP", "LTC", "DOGE", "ADA", "TRY", "ZAR", "MXN", "SGD", "NOK",
       "SEK", "INR", "BRL", "CNH", "HKD", "PLN", "AED", "QAR", "SAR", "KES", "NGN", "UAH",
       "THB", "IDR", "MYR", "PHP", "CHN", "LBP", "EGP", "MAD", "OMR", "BHD", "JOD", "YER",
       "TND", "ARS", "COP", "VND", "DZD", "KRW", "BDT", "PKR", "RUB",
       "CNY", "CLP", "HUF", "CZK", "DKK", "ILS", "TWD", "KZT"}

DIR_WORDS = {
    "CALL": "CALL", "BUY": "CALL", "UP": "CALL", "HIGHER": "CALL", "COMPRA": "CALL", "LONG": "CALL", "ACIMA": "CALL",
    "PUT": "PUT", "SELL": "PUT", "DOWN": "PUT", "LOWER": "PUT", "VENDA": "PUT", "SHORT": "PUT", "ABAIXO": "PUT",
}
DIR_EMOJI = {"🟢": "CALL", "⬆️": "CALL", "⬆": "CALL", "🔼": "CALL", "📈": "CALL", "↗️": "CALL", "⏫": "CALL",
             "🔴": "PUT", "⬇️": "PUT", "⬇": "PUT", "🔽": "PUT", "📉": "PUT", "↘️": "PUT", "⏬": "PUT"}

RE_DIR = re.compile(r"\b(CALL|PUT|BUY|SELL|HIGHER|LOWER|COMPRA|VENDA|LONG|SHORT|ACIMA|ABAIXO)\b")
RE_UPDOWN = re.compile(r"\b(UP|DOWN)\b(?!\s+TO\b)")
_CC = "|".join(sorted(CCY, key=lambda c: -len(c)))
RE_PAIR = re.compile(r"(?<![A-Z])(" + _CC + r")\s?[/\-_]?\s?(" + _CC + r")(?![A-Z])(\s*[-(]?\s*OTC\)?)?")
RE_TIME = re.compile(r"(?<![\d:])([01]?\d|2[0-3])[:hH.]([0-5]\d)(?::([0-5]\d))?(?![\d:])")
RE_TZ = re.compile(r"\b(?:UTC|GMT)\s*([+\-−–])\s*(\d{1,2})(?::?(\d{2}))?")
RE_TZ_ZERO = re.compile(r"\b(?:UTC|GMT)\b(?!\s*[+\-−–]\s*\d)")
RE_EXP_ABS = re.compile(r"(?:EXPIR\w*|EXPIRA\w*|EXP|🕐\s*TIME\s+(?:TO|FOR))\s*(?:TIME)?\s*[:=\-]?\s*(?:AT\s*)?(\d{1,2}[:hH]\d{2}(?::\d{2})?)")
RE_EXP_MIN = re.compile(r"(?<![\d:])(\d{1,3})\s*(?:MINUTES?|MINUTOS?|MINS?|MIN\.?|M)(?![A-Z0-9])")
RE_EXP_M = re.compile(r"(?<![A-Z0-9])M(\d{1,2})(?![A-Z0-9])")
RE_EXP_SEC = re.compile(r"(?<![\d:])(\d{1,3})\s*(?:SECONDS?|SEGUNDOS?|SECS?|SEC\.?|S)(?![A-Z0-9])")
RE_EXP_S = re.compile(r"(?<![A-Z0-9])S(\d{1,3})(?![A-Z0-9])")
RE_MG_WORD = r"(?:MARTINGALE|MARTIN|MG|GALE|G|PROTECTION|PROTE[CÇ][AÃ]O|STEP|LEVEL)"
RE_MG_LINE = re.compile(r"(?:^|[^A-Z])" + RE_MG_WORD + r"\s*[-#]?\s*(\d)\b")
RE_MG_UPTO = re.compile(r"(?:UP\s*TO|MAX(?:IMUM)?|ATÉ|ATE)\s*(\d)\s*(?:" + RE_MG_WORD + r"|MARTINGALES|GALES|STEPS?)")
RE_MG_COUNT = re.compile(r"(?<![\d:])(\d)[ \t]*(?:MARTINGALES?|GALES?|MG|STEPS?)\b")
RE_MG_COLON = re.compile(r"(?:MARTINGALE|MG|GALE)S?\s*:\s*(?:UP\s*TO\s*)?(\d)")
RE_ENTRY_LABEL = re.compile(r"(?:\b(?:ENTRY|ENTRADA|ENTER|TIME|HORA|HORÁRIO|HORARIO|OPEN|START|AT)\b|⏰|🕐|🕑|🕒|⌚)\D{0,12}?"
                            r"(([01]?\d|2[0-3])[:hH]([0-5]\d)(?::([0-5]\d))?)")

RE_WIN = re.compile(r"\b(WIN|WON|WINS|GREEN|ITM|PROFIT|GAIN|VIT[OÓ]RIA|WINNER)\b|WIN[⁰¹²³]|✅")
RE_LOSS = re.compile(r"\b(LOSS|LOST|LOSE|RED|OTM|STOPPED)\b|❌|⛔|🚫")
RE_TIE = re.compile(r"\b(TIE|DRAW|DOJI|REFUND|REFUNDED|EMPATE)\b|🔁\s*REFUND")
RE_WIN_STEP = re.compile(RE_MG_WORD + r"\s*[-#]?\s*(\d)|(\d)\s*(?:ST|ND|RD|TH)?\s*(?:MARTINGALE|GALE|MG|STEP)")
RE_DIRECT = re.compile(r"\b(DIRECT|DIRECT\s+VICTORY|SEM\s*GALE|NO\s*MG|WITHOUT\s*MARTINGALE|FIRST\s*ENTRY|STRAIGHT|SG)\b")
RE_RESULT_WORD = re.compile(r"\b(WIN|WON|WINS|LOSS|LOST|TIE|DOJI|REFUND|REFUNDED|DRAW|ITM|OTM|VIT[OÓ]RIA|EMPATE|GAIN)\b|WIN[⁰¹²³]")
RE_WIN_SUP = re.compile(r"WIN\s*([⁰¹²³⁴⁵⁶⁷])")
SUP = {"⁰": 0, "¹": 1, "²": 2, "³": 3, "⁴": 4, "⁵": 5, "⁶": 6, "⁷": 7}
RE_WIN_GALE_UNKNOWN = re.compile(r"\bWIN\s+(?:WITH|ON|IN)\s+(?:THE\s+)?(?:GALE|MARTINGALE|MG)\b(?!\s*\d)")
RE_CANCEL = re.compile(r"\b(CANCELL?ED|CANCEL|ANNULLED|VOID)\b")
RE_REPORT = re.compile(r"\bREPORT\b")
RE_SESSION_NOTICE = re.compile(r"\bSESSION\b.*\b(STARTED|FINISHED|OVER|STARTING|ENDED)\b|\bTIMEZONE\b", re.S)
RESULT_MAX_LEN = 60        # real result posts are short; longer promo posts with ✅/'WINS' are not results


def looks_like_result(text):
    """Cheap gate: short post with a result word, or a short post starting with ✅/❌/⛔."""
    t = (text or "").strip()
    U = t.upper()
    if not t or len(t) > RESULT_MAX_LEN or RE_SESSION_NOTICE.search(U) or RE_REPORT.search(U):
        return False
    if RE_RESULT_WORD.search(RE_IF_LOSS.sub(" ", U)) or RE_CANCEL.search(U):
        return True
    return t[0] in "✅❌⛔🚫" or len(t) <= 30
RE_IF_LOSS = re.compile(r"\b(?:IF|IN\s+CASE\s+OF|CASE\s+OF|AFTER|ON|EM\s+CASO\s+DE)\s+(?:A\s+)?(?:LOSS|LOST|LOSE|LOSS,)\b")


def _is_result_text(U):
    return bool(RE_RESULT_WORD.search(RE_IF_LOSS.sub(" ", U)))
RE_SUMMARY = re.compile(r"(\d+)\s*(?:WINS?|✅)|(?:WINS?|✅)\s*[:=]\s*(\d+)")
RE_SUMMARY_L = re.compile(r"(\d+)\s*(?:LOSS(?:ES)?|❌)|(?:LOSS(?:ES)?|❌)\s*[:=]\s*(\d+)")


def _tz_offset_s(s, aliases):
    """'UTC-3' / '-03:00' / '+5:30' -> seconds; None if unknown."""
    if s is None:
        return None
    s = s.strip().upper().replace("−", "-").replace("–", "-")
    if s in (aliases or {}):
        s = aliases[s]
    m = re.match(r"^(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", s)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        return sign * (int(m.group(2)) * 3600 + int(m.group(3) or 0) * 60)
    if s in ("UTC", "GMT", "Z"):
        return 0
    return None


def _find_tz(U, cfg):
    aliases = {k.upper(): v for k, v in (cfg.get("tz_aliases") or {}).items()}
    m = RE_TZ.search(U)
    if m:
        sign = "-" if m.group(1) in "-−–" else "+"
        return f"UTC{sign}{m.group(2)}:{m.group(3) or '00'}", _tz_offset_s(f"{sign}{m.group(2)}:{m.group(3) or '00'}", {})
    for name, off in aliases.items():
        if re.search(r"(?<![A-Z])" + re.escape(name) + r"(?![A-Z])", U):
            return name, _tz_offset_s(off, {})
    if RE_TZ_ZERO.search(U):
        return "UTC", 0
    d = cfg.get("default_tz", "UTC+0")
    return d + "(default)", _tz_offset_s(d, aliases) or 0


def _canon_asset(a, b, cfg):
    aliases = {k.upper(): v for k, v in (cfg.get("asset_aliases") or {}).items()}
    s = (a + b).upper()
    return aliases.get(s, s)


def find_asset(U, cfg):
    aliases = {k.upper(): v for k, v in (cfg.get("asset_aliases") or {}).items()}
    for m in RE_PAIR.finditer(U):
        a, b = m.group(1), m.group(2)
        if a in CCY and b in CCY and a != b:
            otc = bool(m.group(3)) or bool(re.search(r"\bOTC\b", U))
            return {"asset_raw": m.group(0).strip(), "asset": _canon_asset(a, b, cfg), "otc": otc, "pos": m.start()}
    for name, canon in aliases.items():
        mm = re.search(r"(?<![A-Z])" + re.escape(name) + r"(?![A-Z])", U)
        if mm:
            return {"asset_raw": name, "asset": canon, "otc": bool(re.search(r"\bOTC\b", U)), "pos": mm.start()}
    return None


def find_direction(U):
    m = RE_DIR.search(U)
    if m:
        return DIR_WORDS[m.group(1)]
    m = RE_UPDOWN.search(U)
    if m:
        return DIR_WORDS[m.group(1)]
    for e, d in DIR_EMOJI.items():
        if e in U:
            return d
    return None


def _hms(s):
    m = re.match(r"(\d{1,2})[:hH.](\d{2})(?::(\d{2}))?", s)
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def find_expiry(U, entry_hms=None):
    """Returns (seconds, how). Strips time-like tokens first so '14:05' isn't read as minutes."""
    m = RE_EXP_ABS.search(U)
    if m and entry_hms:
        h, mi, s = _hms(m.group(1))
        eh, em, es = entry_hms
        d = ((h * 3600 + mi * 60 + s) - (eh * 3600 + em * 60 + es)) % 86400
        if 0 < d <= 4 * 3600:
            return d, "abs"
    T = RE_TIME.sub(" ", U)
    T = re.sub(RE_MG_WORD + r"\s*[-#]?\s*\d", " ", T)
    for rx, mult in ((RE_EXP_SEC, 1), (RE_EXP_S, 1), (RE_EXP_MIN, 60), (RE_EXP_M, 60)):
        m = rx.search(T)
        if m:
            v = int(m.group(1)) * mult
            if 5 <= v <= 4 * 3600:
                return v, "rel"
    return None, None


RE_MG_ANY = re.compile(r"(?:MARTINGALE|\bMG|GALE|PROTE[CÇ][AÃ]O|PROTECTION|\bG\d|\bLEVEL\b)")  # '1️⃣ level At 12:35'


def find_mg(U):
    """Return (count, [explicit HH:MM strings that appear AFTER a martingale word])."""
    times, steps = [], set()
    for line in U.splitlines():
        mw = RE_MG_ANY.search(line)
        if mw:
            seg = line[mw.start():]
            for m in RE_MG_LINE.finditer(" " + seg):
                steps.add(int(m.group(1)))
            for tt in RE_TIME.findall(seg):
                times.append("%s:%s%s" % (tt[0], tt[1], (":" + tt[2]) if tt[2] else ""))
    n = max(steps) if steps else 0
    for rx in (RE_MG_UPTO, RE_MG_COLON, RE_MG_COUNT):
        m = rx.search(U)
        if m:
            n = max(n, int(m.group(1)))
    n = max(n, len(times))
    return n, times


def _resolve_day(h, mi, s, off, msg_date_utc):
    """Local HH:MM:SS (tz offset off) -> UTC epoch nearest to the message time."""
    loc = msg_date_utc + off
    g = time.gmtime(loc)
    base = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, h, mi, s)) - off
    cands = [base - 86400, base, base + 86400]
    # nearest; ties broken towards future (signals are usually posted before entry)
    return min(cands, key=lambda c: (abs(c - msg_date_utc) - (1 if c >= msg_date_utc else 0)))


def _signal_from_fields(asset, direction, time_str, expiry_s, exp_how, tz, off, mg_n, mg_times, msg_date_utc, cfg):
    flags = []
    h, mi, s = _hms(time_str)
    entry = _resolve_day(h, mi, s, off, msg_date_utc)
    if expiry_s is None:
        expiry_s = int(cfg.get("default_expiry_s", 300))
        flags.append("expiry_defaulted")
    mg_n = min(mg_n, int(cfg.get("max_mg_steps", 3)))
    mg_entries = []
    for k in range(1, mg_n + 1):
        if k - 1 < len(mg_times):
            hh, mm, ss = _hms(mg_times[k - 1])
            mg_entries.append(_resolve_day(hh, mm, ss, off, entry))
        else:
            mg_entries.append((mg_entries[-1] if mg_entries else entry) + expiry_s)
    if msg_date_utc > entry + 30:
        flags.append("posted_after_entry")
    if "(default)" in tz:
        flags.append("tz_defaulted")
    return {"asset_raw": asset["asset_raw"], "asset": asset["asset"], "otc": asset["otc"],
            "direction": direction, "expiry_s": int(expiry_s), "entry_utc": int(entry), "tz": tz,
            "mg_entries": mg_entries, "flags": flags}


RE_NOT_ENTRY = re.compile(r"(?:MARTINGALE|\bMG|GALE|PROTE|EXPIR|\bG\d)")


def _entry_time(U):
    for m in RE_ENTRY_LABEL.finditer(U):
        before = U[max(0, m.start() - 20):m.start()].split("\n")[-1]
        if not RE_NOT_ENTRY.search(before) and not RE_NOT_ENTRY.search(m.group(0)):
            return m.group(1)
    # first time not after a martingale / expiry word
    for line in U.splitlines():
        mw = RE_NOT_ENTRY.search(line)
        t = RE_TIME.search(line[:mw.start()] if mw else line)
        if t:
            return t.group(0)
    return None


def _try_templates(line, cfg, msg_date_utc, tz, off):
    for tpl in cfg.get("templates") or []:
        m = re.match(tpl, line)
        if not m:
            continue
        gd = m.groupdict()
        a = find_asset(gd.get("asset", "").upper(), cfg)
        d = DIR_WORDS.get((gd.get("direction") or "").upper())
        if not (a and d and gd.get("time")):
            continue
        exp = gd.get("expiry")
        exp_s = None
        if exp:
            exp_s = int(exp) * 60 if exp.isdigit() else find_expiry(exp.upper())[0]
        ltz, loff = tz, off
        if gd.get("tz"):
            ltz, loff = gd["tz"], _tz_offset_s(gd["tz"], cfg.get("tz_aliases"))
        return a, d, gd["time"], exp_s, ltz, loff
    return None


def parse_result(U, cfg):
    if RE_SUMMARY.search(U) and RE_SUMMARY_L.search(U):
        return "summary", None
    tie = RE_TIE.search(U)
    win = RE_WIN.search(U)
    loss = RE_LOSS.search(U)
    a = find_asset(U, cfg)
    asset = a["asset"] if a else None
    if RE_CANCEL.search(U) and not RE_WIN_SUP.search(U):
        return "result", {"claim": "CANCEL", "step": None, "asset": asset}
    if tie and not win:
        return "result", {"claim": "TIE", "step": None, "asset": asset}
    sup = RE_WIN_SUP.search(U)
    if sup:   # 'WIN¹' = won at Martingale level 1
        return "result", {"claim": "WIN", "step": SUP[sup.group(1)], "asset": asset}
    if win and not loss:
        step = 0
        m = RE_WIN_STEP.search(U)
        if RE_WIN_GALE_UNKNOWN.search(U) and not RE_DIRECT.search(U):
            step = None          # 'WIN WITH GALE' = won at some Martingale level >= 1 (not said which)
        elif m and not RE_DIRECT.search(U):
            step = int(m.group(1) or m.group(2))
        return "result", {"claim": "WIN", "step": step, "asset": asset}
    if loss and not win:
        return "result", {"claim": "LOSS", "step": None, "asset": asset}
    if win and loss:
        # e.g. "❌ first entry ... ✅ MG1 win" -> win at MG step
        m = RE_WIN_STEP.search(U)
        if m and win.start() > loss.start():
            return "result", {"claim": "WIN", "step": int(m.group(1) or m.group(2)), "asset": asset}
        return "unparsed", None
    return None, None


def _weekend(t):
    """Retail FX closed: Fri 21:00 UTC .. Sun 21:00 UTC (approx.)."""
    g = time.gmtime(t)
    h = g.tm_wday * 24 + g.tm_hour   # Mon=0
    return 4 * 24 + 21 <= h < 6 * 24 + 21


def _post_signals(sigs, cfg):
    """Channel rule for pairs without an 'OTC' marker (cfg unmarked_otc: weekend|always|never)."""
    mode = str(cfg.get("unmarked_otc") or "never")
    for s in sigs:
        if s["otc"] or mode == "never":
            continue
        if mode == "always" or (mode == "weekend" and _weekend(s["entry_utc"])):
            s["otc"] = True
            s["flags"].append("otc_assumed")
    return sigs


def _split_appended_result(text):
    """Signal card later edited to append its result ('...HOW TO START?\n━━━━\n✅ WIN¹ ✅ - ...').
    -> (card text, result text) or None."""
    lines = text.rstrip().splitlines()
    if len(lines) < 4:
        return None
    last = lines[-1].strip()
    if not (last and last[0] in "✅❌⛔" and looks_like_result(last)):
        return None
    card = "\n".join(l for l in lines[:-1] if not re.fullmatch(r"\s*[━─—=_\-]{3,}\s*", l))
    return card, last


def _next_mark(t, step=300, min_lead_s=1):
    """Snad's entry rule for signals without a time: the next clock mark of the signal's expiry strictly after t,
    counted from UTC midnight (5 min: 09:16 -> 09:20, 09:10:00 -> 09:15; 1 min: next minute; 3 min: :00, :03 ..;
    1 h: next hour); a mark less than min_lead_s away is too close to place, so skip it. Same rule as
    po_demo.mg.expiry_boundary."""
    step = int(step)
    day = int(t) // 86400 * 86400
    nxt = min(day + (int(t - day) // step + 1) * step, day + 86400)
    if nxt - t < min_lead_s:
        return _next_mark(nxt, step, 0)
    return nxt


RE_PO_SIGNAL = re.compile(r"SIGNAL\s*(⬆|⬇|↑|↓)")
# Asset names may hold '-', '/', '.', '#' or spaces ('TON-USD_otc', '#AAPL_otc', 'UKBrent_otc').
RE_PO_ASSET = re.compile(r"ASSET\s*:\s*([A-Z0-9#./ \-]+?)(_OTC)?\s*$", re.M)
RE_PO_PAYOUT = re.compile(r"PAYOUT\s*:\s*(\d{1,3})\s*%")
RE_PO_ACC = re.compile(r"ACCURACY\s*:\s*(\d{1,3})\s*%")
RE_PO_EXP = re.compile(r"EXPIRATION\s*:\s*([SMH])(\d{1,3})")
PO_EXP_UNIT = {"S": 1, "M": 60, "H": 3600}


def _parse_po_signal_bot(U, msg_date_utc, out):
    """Pocket Option signal bot card: 'SIGNAL ⬇ / Asset: YERUSD_otc / Payout: 85% / Accuracy: 86% /
    Expiration: M5' (also S30, M1, M2, M3, M15, M30, H1). It has no entry time, so the entry is the next mark of
    its own expiry after the post (M5: next 5-minute mark, M1: next minute, H1: next hour)."""
    m, a = RE_PO_SIGNAL.search(U), RE_PO_ASSET.search(U)
    if not (m and a):
        out["note"] = "po signal bot chatter (not a signal)"
        return out
    e = RE_PO_EXP.search(U)
    expiry_s = int(e.group(2)) * PO_EXP_UNIT[e.group(1)] if e else 300
    if expiry_s <= 0:
        expiry_s, e = 300, None
    # entry_aligned_5min is kept on 5-minute cards so readers from before flexible expiry see what they always saw
    flags = ["entry_aligned"] + (["entry_aligned_5min"] if expiry_s == 300 else [])
    flags += [] if e else ["expiry_defaulted"]
    for rx, name in ((RE_PO_PAYOUT, "payout"), (RE_PO_ACC, "accuracy")):
        v = rx.search(U)
        if v:
            flags.append(f"{name}_{v.group(1)}")
    sig = {"asset_raw": a.group(0).split(":", 1)[1].strip(), "asset": a.group(1), "otc": bool(a.group(2)),
           "direction": "CALL" if m.group(1) in "⬆↑" else "PUT", "expiry_s": int(expiry_s),
           "entry_utc": int(_next_mark(msg_date_utc, expiry_s)), "tz": "UTC+0", "mg_entries": [], "flags": flags}
    out["kind"], out["signals"], out["note"] = "signal", [sig], "po signal bot card"
    return out


def parse_message(text, msg_date_utc, cfg):
    cfg = cfg or {}
    if cfg.get("format") == "po_signal_bot":
        out = {"kind": "other", "signals": [], "result": None, "note": ""}
        if not text or not text.strip():
            out["note"] = "empty/media"
            return out
        return _parse_po_signal_bot(text.upper(), msg_date_utc, out)
    sp = _split_appended_result(text or "")
    if sp:
        r = parse_message(sp[0], msg_date_utc, cfg)
        if r["kind"] == "signal":
            kind, res = parse_result(sp[1].upper(), cfg)
            if kind == "result":
                r["result"] = res
                r["note"] = (r["note"] + "; " if r["note"] else "") + "result appended to the signal post"
            return r
    out = {"kind": "other", "signals": [], "result": None, "note": ""}
    if not text or not text.strip():
        out["note"] = "empty/media"
        return out
    U = text.upper().replace("−", "-")
    tz, off = _find_tz(U, cfg)
    if RE_REPORT.search(U):      # session/daily/operations reports list old trades: never new signals
        out["kind"], out["note"] = "summary", "report post (stored, not used as signals/results)"
        return out

    # 1) per-line templates / list format (several signals in one message)
    lines = [l for l in U.splitlines() if l.strip()]
    line_sigs = []
    msg_exp, _ = find_expiry(U)
    mg_n_msg, _ = find_mg(U)
    for line in lines:
        t = _try_templates(line, cfg, msg_date_utc, tz, off)
        if t:
            a, d, ts, exp_s, ltz, loff = t
            if not exp_s:
                exp_s, _ = find_expiry(U, _hms(ts))
            line_sigs.append(_signal_from_fields(a, d, ts, exp_s or msg_exp, "tpl", ltz, loff, mg_n_msg, [], msg_date_utc, cfg))
            continue
        a, d, tm = find_asset(line, cfg), find_direction(line), RE_TIME.search(line)
        if a and d and tm and not _is_result_text(line):
            e, _ = find_expiry(line)
            line_sigs.append((a, d, tm.group(0), e))
    tpl_sigs = [s for s in line_sigs if isinstance(s, dict)]
    raw_line = [s for s in line_sigs if not isinstance(s, dict)]
    if tpl_sigs or len(raw_line) >= 2:
        for (a, d, ts, e) in raw_line:
            tpl_sigs.append(_signal_from_fields(a, d, ts, e or msg_exp, "rel", tz, off, mg_n_msg, [], msg_date_utc, cfg))
        out["kind"], out["signals"] = "signal", _post_signals(sorted(tpl_sigs, key=lambda s: s["entry_utc"]), cfg)
        out["note"] = f"list format, {len(tpl_sigs)} signals"
        return out

    # 2) single generic signal
    asset = find_asset(U, cfg)
    direction = find_direction(U)
    et = _entry_time(U)
    if asset and direction and et and not _is_result_text(U):
        exp_s, how = find_expiry(U, _hms(et))
        mg_n, mg_times = find_mg(U)
        # an explicit MG time equal to the entry time is not a martingale time
        mg_times = [t for t in mg_times if _hms(t) != _hms(et)]
        sig = _signal_from_fields(asset, direction, et, exp_s, how, tz, off, mg_n, mg_times, msg_date_utc, cfg)
        out["kind"], out["signals"] = "signal", _post_signals([sig], cfg)
        return out

    # 3) result post (short posts only; promo text with ✅ / 'WINS' is not a result)
    if looks_like_result(text):
        kind, res = parse_result(U, cfg)
    elif RE_SUMMARY.search(U) and RE_SUMMARY_L.search(U):
        kind, res = "summary", None
    else:
        kind, res = None, None
    if kind == "result":
        out["kind"], out["result"] = "result", res
        return out
    if kind == "summary":
        out["kind"], out["note"] = "summary", "daily/period summary (stored, not used)"
        return out
    if kind == "unparsed":
        out["kind"], out["note"] = "unparsed", "ambiguous result (both win and loss markers)"
        return out
    # 4) looks like a signal but incomplete -> unparsed (logged)
    if asset or direction or RE_EXP_M.search(U):
        missing = [n for n, v in (("asset", asset), ("direction", direction), ("time", et)) if not v]
        out["kind"], out["note"] = "unparsed", "partial signal, missing " + ",".join(missing)
        return out
    out["note"] = "no signal/result markers"
    return out
