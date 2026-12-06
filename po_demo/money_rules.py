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


# Tournament accounts (free Pocket Option tournaments, T units, never a re-buy). The hard stake ceiling is a code
# constant: the dashboard refuses a higher max stake, and po_demo's config can only lower it.
TOURNAMENT_STAKE_HARD_MAX = 25.0
TOURNAMENT_START_BALANCE = 100.0
TOURNAMENT_MAX_START_BALANCE = 1_000_000.0
TOURNAMENT_DEFAULT_MAX_STAKE = 25.0
# Sized for a T100 balance: base T1, Martingale up to MG4 (at 85% payout 1, 2.18, 4.74, 10.31, 22.44; a full loss
# costs T40.67), and a full-ladder-cost cap of T45 so a ladder only starts when its full loss fits that.
TOURNAMENT_DEFAULTS: dict[str, Any] = {
    **DEFAULTS,
    "max_level": 4,
    "max_ladder_cost": 45.0,
}


def validate_tournament(v: dict[str, Any], start_balance: float, max_stake: float) -> dict[str, str]:
    """Extra rules for a tournament account's money set, on top of `validate`: the full-ladder-cost cap must be on
    and fit the start balance, and the base stake must fit the max stake per order."""
    err: dict[str, str] = {}
    cap = v.get("max_ladder_cost")
    if cap is None:
        err["max_ladder_cost"] = "A tournament account needs the ladder cost cap switched on."
    elif _num(cap) and cap > start_balance:
        err["max_ladder_cost"] = f"At most the tournament start balance ({start_balance:g})."
    base = v.get("base_stake")
    if _num(base) and base > max_stake:
        err["base_stake"] = f"At most the max stake per order ({max_stake:g})."
    return err


def check_tournament_limits(start_balance: Any, max_stake: Any) -> dict[str, str]:
    """{field: message} for a tournament's start balance and max stake per order; empty when both are fine."""
    err: dict[str, str] = {}
    if not _num(start_balance) or not 1 <= start_balance <= TOURNAMENT_MAX_START_BALANCE:
        err["start_balance"] = f"Between 1 and {TOURNAMENT_MAX_START_BALANCE:,.0f}."
    if not _num(max_stake) or not MIN_STAKE <= max_stake <= TOURNAMENT_STAKE_HARD_MAX:
        err["max_stake"] = f"Between {MIN_STAKE:g} and the hard ceiling {TOURNAMENT_STAKE_HARD_MAX:g}."
    elif not _cents(max_stake):
        err["max_stake"] = "Use at most 2 decimals."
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
