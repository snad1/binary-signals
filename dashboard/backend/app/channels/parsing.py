"""Sample parsing with the recorder's own parser (`recorder/bs/parser.py`, imported read-only).

The parser config is built the way `recorder/bs/store.py: parser_cfg` builds it: the global `parser:` section of
recorder/config.yaml overridden by the channel's timezone, expiry, Martingale levels, unmarked-OTC rule, templates and
format. PARSER_DEFAULTS mirrors that global section; a test fails if the two drift apart.
"""
from datetime import UTC, datetime
from typing import Any

from recorder.bs import parser as recorder_parser

from . import fields

PARSER_DEFAULTS: dict[str, Any] = {
    "default_tz": "UTC-4",
    "tz_aliases": {"BRASILIA": "-03:00", "BRT": "-03:00", "IST": "+05:30", "WAT": "+01:00", "GHANA": "+00:00",
                   "EST": "-05:00", "MSK": "+03:00"},
    "default_expiry_s": 300,
    "max_mg_steps": 3,
    "asset_aliases": {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "BITCOIN": "BTCUSD", "ETHEREUM": "ETHUSD"},
    "templates": [
        r"^\s*M(?P<expiry>\d{1,2})\s*[;|,]\s*(?P<asset>[A-Z/]{6,9}(?:[ -]?OTC)?)\s*[;|,]\s*(?P<time>\d{1,2}:\d{2})"
        r"\s*[;|,]\s*(?P<direction>CALL|PUT)\s*$",
        r"^\s*(?P<time>\d{1,2}:\d{2})\s*[;|,]\s*(?P<asset>[A-Z/]{6,9}(?:[ -]?OTC)?)\s*[;|,]\s*(?P<direction>CALL|PUT)"
        r"\s*(?:[;|,]\s*M(?P<expiry>\d{1,2}))?\s*$",
    ],
}


def parser_cfg(ch: dict[str, Any], at: datetime) -> dict[str, Any]:
    """Recorder parser settings for one channel. `ch` has tz, expiry_s, max_mg, unmarked_otc, templates, format.
    IANA zones are turned into the fixed offset in force at `at`, since the parser reads offsets only."""
    p = dict(PARSER_DEFAULTS)
    p["default_tz"] = fields.recorder_tz(ch["tz"], at)
    p["default_expiry_s"] = int(ch["expiry_s"])
    p["max_mg_steps"] = int(ch["max_mg"])
    p["unmarked_otc"] = ch["unmarked_otc"]
    custom = list(ch["templates"]) if ch["format"] == "custom" else []
    p["templates"] = custom + list(PARSER_DEFAULTS["templates"])
    p["format"] = "po_signal_bot" if ch["format"] == "po_signal_bot" else ""
    return p


def _when(epoch: int, tz: str) -> dict[str, str]:
    return {"utc": datetime.fromtimestamp(epoch, UTC).isoformat(), "channel": fields.local_time(epoch, tz).isoformat()}


def _signal(s: dict[str, Any], tz: str) -> dict[str, Any]:
    return {"asset": s["asset"], "asset_raw": s["asset_raw"], "otc": bool(s["otc"]), "direction": s["direction"],
            "expiry_s": int(s["expiry_s"]), "entry": _when(int(s["entry_utc"]), tz), "tz_used": s["tz"],
            "martingale": [_when(int(t), tz) for t in s["mg_entries"]], "flags": list(s["flags"])}


def _why(kind: str, note: str) -> str:
    if kind == "result":
        return "A result post, not a signal."
    if kind == "summary":
        return "A report or summary post, not a signal."
    return note or "No signal found."


def preview(text: str, posted_at: datetime, ch: dict[str, Any]) -> dict[str, Any]:
    """Parse one sample as the recorder would. Returns kind, signals (entry in UTC and channel time, expiry,
    Martingale times), result line and, when no signal came out, the reason."""
    epoch = int(posted_at.timestamp())
    try:
        r = recorder_parser.parse_message(text, epoch, parser_cfg(ch, posted_at))
    except Exception as e:  # noqa: BLE001 - a bad template must not take the page down
        return {"ok": False, "kind": "error", "note": "", "signals": [], "result": None,
                "why": f"The parser stopped on this sample ({type(e).__name__}). Check the templates."}
    ok = r["kind"] == "signal" and bool(r["signals"])
    res = r.get("result")
    return {"ok": ok, "kind": r["kind"], "note": r.get("note") or "",
            "signals": [_signal(s, ch["tz"]) for s in r["signals"]],
            "result": {"claim": res["claim"], "step": res.get("step"), "asset": res.get("asset")} if res else None,
            "why": None if ok else _why(r["kind"], r.get("note") or "")}
