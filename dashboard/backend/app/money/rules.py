"""Money and Martingale settings of one PO account (Epic 5): defaults, validation, diff, risk and the po-demo
config.json mapping.

Values are plain dicts with the keys of DEFAULTS. Caps that are switched off are None. The staking rule itself
lives in po_demo.mg and is never reimplemented here (see preview.py).
"""
import math
from typing import Any

from po_demo.config import Settings as BotSettings

EXPIRIES = (60, 120, 180, 300, 600, 900, 1800, 3600)
MAX_LEVELS = 10
MIN_STAKE = 1.0
MAX_MONEY = 10_000_000.0
MAX_HOLD_H = 168.0
# The live config.json switches the ladder cost and exposure caps off by setting them to 100000; the export writes
# that value for "off" and the import reads anything at or above it as "off".
OFF_VALUE = 100_000.0

# Today's live demo bot: po_demo defaults plus /opt/po-demo/config.json (min entry 70, both caps 100000 = off).
DEFAULTS: dict[str, Any] = {
    "base_stake": 1.0,
    "expiry_s": 300,
    "max_level": 7,
    "min_payout_pct": 60.0,
    "min_entry_payout_pct": 70.0,
    "hold_below_pct": 70.0,
    "hold_max_h": 24.0,
    "max_ladder_cost": None,
    "exposure_cap": None,
    "daily_loss_stop": None,
    "daily_profit_target": None,
}
KEYS = tuple(DEFAULTS)
CAPS = ("max_ladder_cost", "exposure_cap", "daily_loss_stop", "daily_profit_target")

LABELS = {
    "base_stake": "Base stake",
    "expiry_s": "Expiry",
    "max_level": "Martingale levels",
    "min_payout_pct": "Hard payout floor",
    "min_entry_payout_pct": "Minimum payout to start",
    "hold_below_pct": "Hold below payout",
    "hold_max_h": "Hold time limit",
    "max_ladder_cost": "Ladder cost cap",
    "exposure_cap": "Open exposure cap",
    "daily_loss_stop": "Daily loss stop",
    "daily_profit_target": "Daily profit target",
}

# Which direction of a change raises risk: "up" = a higher number (or switching a cap off), "down" = a lower one.
RISK_DIRECTION = {
    "base_stake": "up",
    "max_level": "up",
    "min_payout_pct": "down",
    "min_entry_payout_pct": "down",
    "hold_below_pct": "down",
    "max_ladder_cost": "up",
    "exposure_cap": "up",
    "daily_loss_stop": "up",
    "daily_profit_target": "up",
}


def defaults() -> dict[str, Any]:
    return dict(DEFAULTS)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _cents(v: float) -> bool:
    return abs(round(v * 100) - v * 100) < 1e-6


def validate(v: dict[str, Any]) -> dict[str, str]:
    """{key: plain message} for every invalid value; empty when the set can be saved."""
    err: dict[str, str] = {}
    for k in KEYS:
        if k not in v:
            err[k] = "Missing."
        elif v[k] is None and k not in CAPS:
            err[k] = "Required."
        elif v[k] is not None and not _num(v[k]):
            err[k] = "Must be a number."
    if err:
        return err
    base = v["base_stake"]
    if base < MIN_STAKE:
        err["base_stake"] = f"At least {MIN_STAKE:.2f}: Pocket Option's smallest stake."
    elif base > MAX_MONEY:
        err["base_stake"] = "Too large."
    elif not _cents(base):
        err["base_stake"] = "Use at most 2 decimals (cents)."
    if v["expiry_s"] not in EXPIRIES:
        err["expiry_s"] = "Pick one of " + ", ".join(f"{e // 60} min" for e in EXPIRIES) + "."
    lv = v["max_level"]
    if lv != int(lv) or not 0 <= lv <= MAX_LEVELS:
        err["max_level"] = f"A whole number from 0 (no Martingale) to {MAX_LEVELS}."
    floor = v["min_payout_pct"]
    if not 1 <= floor <= 100:
        err["min_payout_pct"] = "Between 1 and 100 %."
    for k in ("min_entry_payout_pct", "hold_below_pct"):
        if v[k] > 100:
            err[k] = "At most 100 %."
        elif v[k] < floor:
            err[k] = f"Cannot be under the hard payout floor ({floor:g} %)."
    if not 0 < v["hold_max_h"] <= MAX_HOLD_H:
        err["hold_max_h"] = f"More than 0 and at most {MAX_HOLD_H:g} hours."
    for k in CAPS:
        c = v[k]
        if c is None:
            continue
        if c <= 0:
            err[k] = "Must be more than 0 when on. Switch it off instead."
        elif c > MAX_MONEY:
            err[k] = "Too large. Switch it off instead."
        elif k in ("max_ladder_cost", "exposure_cap") and "base_stake" not in err and c < base:
            err[k] = f"Below the base stake ({base:.2f}): no ladder could ever start."
    return err


def normalize(v: dict[str, Any]) -> dict[str, Any]:
    """Canonical types for a VALID set: ints for expiry and levels, floats elsewhere, money in cents."""
    out: dict[str, Any] = {}
    for k in KEYS:
        x = v[k]
        if x is None:
            out[k] = None
        elif k in ("expiry_s", "max_level"):
            out[k] = int(x)
        elif k in ("base_stake",) + CAPS:
            out[k] = round(float(x), 2)
        else:
            out[k] = float(x)
    return out


def diff(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """[{key, label, old, new, raises_risk}] for every key whose value changed."""
    out = []
    for k in KEYS:
        if old.get(k) != new.get(k):
            out.append({"key": k, "label": LABELS[k], "old": old.get(k), "new": new.get(k),
                         "raises_risk": raises_risk(k, old.get(k), new.get(k))})
    return out


def raises_risk(key: str, old: Any, new: Any) -> bool:
    """Higher base, more levels, lower payout minimums, a cap or target switched off or raised."""
    direction = RISK_DIRECTION.get(key)
    if direction is None or old == new:
        return False
    if key in CAPS:
        if new is None:
            return True
        if old is None:
            return False
    return new > old if direction == "up" else new < old


def risky_keys(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    return [d["key"] for d in diff(old, new) if d["raises_risk"]]


def to_po_config(v: dict[str, Any]) -> dict[str, Any]:
    """The money keys of the po-demo config.json these values would give, in po_demo.config.Settings units.
    Caps that are off become OFF_VALUE, as in the live file. The daily stop and target have no bot setting yet."""
    out = {
        "base_stake": v["base_stake"],
        "expiry_s": v["expiry_s"],
        "max_level": v["max_level"],
        "min_payout_pct": v["min_payout_pct"],
        "min_entry_payout_pct": v["min_entry_payout_pct"],
        "hold_below_pct": v["hold_below_pct"],
        "hold_max_s": round(v["hold_max_h"] * 3600),
        "max_ladder_cost": OFF_VALUE if v["max_ladder_cost"] is None else v["max_ladder_cost"],
        "exposure_cap": OFF_VALUE if v["exposure_cap"] is None else v["exposure_cap"],
    }
    return out


def bot_reads_today(po_cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(keys the running bot applies from config.json, keys it ignores today), found by asking po_demo.config
    itself: a key counts as read when Settings.apply() changes the field."""
    read, ignored = [], []
    for k in po_cfg:
        default = getattr(BotSettings(), k)
        s = BotSettings()
        s.apply({k: default + 1})
        (read if getattr(s, k) != default else ignored).append(k)
    return read, ignored


def from_po_config(cfg: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Values equal to what the bot runs with this config.json: po_demo defaults, then Settings.apply() (the bot's
    own loader). Returns (values, warnings). Keys the bot does not read are reported, not imported."""
    s = BotSettings().apply(cfg)
    warnings = []
    ignored = [k for k in ("base_stake", "expiry_s", "max_level", "min_payout_pct") if k in cfg]
    for k in ignored:
        warnings.append(f"{k} is in the file but the bot does not read it from config.json; imported the value the "
                        f"bot runs with ({getattr(s, k):g}).")
    if s.min_running_payout_pct != BotSettings().min_running_payout_pct:
        warnings.append(f"min_running_payout_pct {s.min_running_payout_pct:g} is not a dashboard setting; "
                        "not imported.")

    def cap(x: float) -> float | None:
        return None if x >= OFF_VALUE else x

    v = {
        "base_stake": s.base_stake,
        "expiry_s": s.expiry_s,
        "max_level": s.max_level,
        "min_payout_pct": s.min_payout_pct,
        "min_entry_payout_pct": s.min_entry_payout_pct,
        "hold_below_pct": s.hold_below_pct,
        "hold_max_h": s.hold_max_s / 3600,
        "max_ladder_cost": cap(s.max_ladder_cost),
        "exposure_cap": cap(s.exposure_cap),
        "daily_loss_stop": None,
        "daily_profit_target": None,
    }
    return v, warnings
