"""Money and Martingale settings rules shared by the dashboard and the bot (Epic 5, Epic 8).

The dashboard validates a saved set with `validate`; the bot validates what it pulls from the dashboard with the
same function, so it never trades with a set the dashboard would refuse. Values are plain dicts with the keys of
DEFAULTS; caps that are switched off are None. Stdlib only: the bot's venv has no extra packages.
"""
import math
from typing import Any

EXPIRIES = (60, 120, 180, 300, 600, 900, 1800, 3600)
# Order lengths the bot sends to Pocket Option (its quick-trade range is 5 s to 4 h); a signal outside them is skipped.
MIN_EXPIRY_S = 5
MAX_EXPIRY_S = 4 * 3600
# "signal": each ladder uses the signal's own expiry (the channel default when the post states none), and the
# money expiry only when the signal carries none at all. "fixed": every ladder uses the money expiry (override).
EXPIRY_MODES = ("signal", "fixed")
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
    "expiry_mode": "signal",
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


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _cents(v: float) -> bool:
    return abs(round(v * 100) - v * 100) < 1e-6


def validate(v: dict[str, Any]) -> dict[str, str]:
    """{key: plain message} for every invalid value; empty when the set can be saved."""
    err: dict[str, str] = {}
    for k in KEYS:
        if k == "expiry_mode":
            if v.get(k) not in EXPIRY_MODES:
                err[k] = "Pick signal (each signal's own expiry) or fixed."
            continue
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


def to_po_config(v: dict[str, Any]) -> dict[str, Any]:
    """The money keys of the po-demo config.json these values would give, in po_demo.config.Settings units.
    Caps that are off become OFF_VALUE, as in the live file. The daily stop and target have no bot setting yet."""
    return {
        "base_stake": v["base_stake"],
        "expiry_s": v["expiry_s"],
        "expiry_mode": v["expiry_mode"],
        "max_level": v["max_level"],
        "min_payout_pct": v["min_payout_pct"],
        "min_entry_payout_pct": v["min_entry_payout_pct"],
        "hold_below_pct": v["hold_below_pct"],
        "hold_max_s": round(v["hold_max_h"] * 3600),
        "max_ladder_cost": OFF_VALUE if v["max_ladder_cost"] is None else v["max_ladder_cost"],
        "exposure_cap": OFF_VALUE if v["exposure_cap"] is None else v["exposure_cap"],
    }
