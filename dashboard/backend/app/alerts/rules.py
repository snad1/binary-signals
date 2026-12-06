"""The alert rule catalogue and how a user's saved settings combine with the defaults.

Each rule has at most one threshold. Defaults apply only to the account's own user: the owner, who may set rules on
every account, gets alerts on another user's account only after switching a rule on there.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class RuleDef:
    key: str
    label: str
    help: str
    default_on: bool
    threshold_label: str | None = None
    unit: str | None = None
    default: float | None = None
    min: float | None = None
    max: float | None = None
    integer: bool = True


RULES: tuple[RuleDef, ...] = (
    RuleDef("bot_quiet", "Bot quiet",
            "The bot did nothing for this long while a signal from its channels was waiting, or (dashboard mode) "
            "it sent no status report for this long.", True, "Quiet for", "min", 15, 2, 1440),
    RuleDef("disconnected", "Disconnected or demo not verified",
            "The bot reports it is not connected to Pocket Option, or has not proved the account is DEMO, for this "
            "long.", True, "For", "min", 5, 1, 1440),
    RuleDef("halt", "HALT", "The bot wrote a HALT file and stopped trading until it is cleared.", True),
    RuleDef("deep_mg", "Deep Martingale", "A running ladder reached this Martingale level or deeper.", True,
            "Level", "MG", 5, 1, 10),
    RuleDef("long_hold", "Ladder holding", "A running ladder has been holding (payout too low for the next level) "
            "for longer than this; 0 sends it as soon as a ladder starts holding.", True, "Longer than", "min", 30, 0,
            2880),
    RuleDef("daily_stop", "Daily stop hit", "The daily loss stop or the daily profit target stopped new ladders for "
            "today.", True),
    RuleDef("full_loss", "Full ladder loss", "A ladder lost every level.", True),
    RuleDef("low_balance", "Low balance", "The balance fell below this amount.", False, "Below", "$", 100, 0,
            1_000_000, integer=False),
    RuleDef("out_of_sync", "Settings out of sync", "The bot runs another settings version than the newest saved "
                                                   "one for longer than this.", True, "For", "min", 5, 1, 1440),
    RuleDef("tournament_guard", "Tournament guard tripped",
            "Tournament accounts: the tournament worker's guard stopped it (for example an order confirmed on the "
            "real balance). It stays stopped until the HALT file is removed by hand.", True),
)
BY_KEY = {r.key: r for r in RULES}
# one-off rules: sent once per ladder, no "resolved" message
EVENT_RULES = frozenset({"full_loss"})


@dataclass(frozen=True)
class Effective:
    rule: str
    enabled: bool
    threshold: float | None
    is_default: bool


def effective(saved: dict[str, tuple[bool, float | None]], is_account_user: bool) -> dict[str, Effective]:
    """Every rule for one (user, account): the saved (enabled, threshold) where there is one, else the default
    (on only for the account's own user)."""
    out = {}
    for r in RULES:
        if r.key in saved:
            on, thr = saved[r.key]
            out[r.key] = Effective(r.key, on, r.default if thr is None else thr, False)
        else:
            out[r.key] = Effective(r.key, r.default_on and is_account_user, r.default, True)
    return out


def check_threshold(rule: str, value: float | None) -> float | None:
    """The threshold to store for a rule, or ValueError with a plain reason."""
    r = BY_KEY[rule]
    if r.threshold_label is None:
        if value is not None:
            raise ValueError(f"{r.label} has no threshold")
        return None
    if value is None:
        return r.default
    if r.min is not None and value < r.min or r.max is not None and value > r.max:
        raise ValueError(f"{r.label}: {r.threshold_label.lower()} must be between {r.min:g} and {r.max:g}")
    if r.integer and value != int(value):
        raise ValueError(f"{r.label}: {r.threshold_label.lower()} must be a whole number")
    return float(value)
