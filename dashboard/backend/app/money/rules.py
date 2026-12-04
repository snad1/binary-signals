"""Money and Martingale settings of one PO account (Epic 5): defaults, validation, diff, risk and the po-demo
config.json mapping.

Values are plain dicts with the keys of DEFAULTS. Caps that are switched off are None. The staking rule itself
lives in po_demo.mg and is never reimplemented here (see preview.py). The defaults, the validation and the
config.json mapping live in po_demo.money_rules, so the bot checks what it pulls with the very same rules (Epic 8).
"""
from typing import Any

from po_demo.config import Settings as BotSettings
from po_demo.money_rules import (
    CAPS,
    DEFAULTS,
    EXPIRIES,
    KEYS,
    MAX_HOLD_H,
    MAX_LEVELS,
    MAX_MONEY,
    MIN_STAKE,
    OFF_VALUE,
    to_po_config,
    validate,
)

__all__ = ["CAPS", "DEFAULTS", "EXPIRIES", "KEYS", "MAX_HOLD_H", "MAX_LEVELS", "MAX_MONEY", "MIN_STAKE", "OFF_VALUE",
           "LABELS", "bot_reads_today", "defaults", "diff", "from_po_config", "normalize", "raises_risk",
           "risky_keys", "to_po_config", "validate"]

LABELS = {
    "base_stake": "Base stake",
    "expiry_s": "Expiry",
    "expiry_mode": "Expiry source",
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


def normalize(v: dict[str, Any]) -> dict[str, Any]:
    """Canonical types for a VALID set: ints for expiry and levels, floats elsewhere, money in cents."""
    out: dict[str, Any] = {}
    for k in KEYS:
        x = v[k]
        if k == "expiry_mode":
            out[k] = str(x)
        elif x is None:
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


def bot_reads_today(po_cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(keys the running bot applies from config.json, keys it ignores today), found by asking po_demo.config
    itself: a key counts as read when Settings.apply() changes the field."""
    read, ignored = [], []
    for k in po_cfg:
        default = getattr(BotSettings(), k)
        s = BotSettings()
        s.apply({k: default + "x" if isinstance(default, str) else default + 1})
        (read if getattr(s, k) != default else ignored).append(k)
    return read, ignored


def from_po_config(cfg: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Values equal to what the bot runs with this config.json: po_demo defaults, then Settings.apply() (the bot's
    own loader). Returns (values, warnings). Keys the bot does not read are reported, not imported. A file-mode bot
    always uses one fixed expiry, so the import says `expiry_mode: fixed` (the dashboard default is `signal`)."""
    s = BotSettings().apply(cfg)
    warnings = []
    ignored = [k for k in ("base_stake", "expiry_s", "expiry_mode", "max_level", "min_payout_pct") if k in cfg]
    for k in ignored:
        runs = getattr(s, k)
        warnings.append(f"{k} is in the file but the bot does not read it from config.json; imported the value the "
                        f"bot runs with ({runs if isinstance(runs, str) else format(runs, 'g')}).")
    if s.min_running_payout_pct != BotSettings().min_running_payout_pct:
        warnings.append(f"min_running_payout_pct {s.min_running_payout_pct:g} is not a dashboard setting; "
                        "not imported.")

    def cap(x: float) -> float | None:
        return None if x >= OFF_VALUE else x

    v = {
        "base_stake": s.base_stake,
        "expiry_s": s.expiry_s,
        "expiry_mode": s.expiry_mode,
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
