"""Which alert conditions hold for one PO account right now: a pure function of the account's facts, the user's
effective rules and the time, so every rule is tested on fixture snapshots and status rows without a server.

A condition is identified by (rule, key); the evaluator (engine.py) keeps it de-duplicated until it clears. `since`
is when the condition began if the data says so (e.g. the bot's version mismatch); otherwise the evaluator counts
from when it first saw the condition. `min_s` is how long it must hold before an alert goes out.
"""
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..live import status as st
from ..live.status import BotData
from .rules import BY_KEY, Effective

# the bot reports every 30 s; a report older than this is not a live picture of the bot (same as the Live page)
STATUS_FRESH_S = 120.0
# a full loss older than this when first seen is history, not news (covers a dashboard restart or redeploy)
EVENT_WINDOW_S = 3600.0


@dataclass
class StatusFacts:
    """The bot's newest report (bot_status row), times as epoch seconds."""
    received_at: float
    connected: bool
    demo_verified: bool
    balance: float | None
    halted: bool
    halt_reason: str | None
    applied_version: str | None
    mismatch_since: float | None
    daily_stop: str | None
    daily_pnl: float | None
    mode: str | None = None
    tournament_guard: str | None = None
    # real-money workers: the server said isDemo 0 on this connection
    real_verified: bool = False


@dataclass
class Facts:
    account_id: int
    label: str
    # "ok": `bot` holds the snapshot; "none": the bot wrote nothing yet; "unreadable": no snapshot could be made
    bot_state: str = "none"
    bot: BotData | None = None
    signals_ok: bool = False
    newest_signal: float | None = None
    halt_file: bool = False
    status: StatusFacts | None = None
    latest_version: str | None = None
    kind: str = "demo"


@dataclass
class Condition:
    rule: str
    key: str
    title: str
    body: str
    since: float | None = None
    min_s: float = 0.0


@dataclass
class Result:
    conditions: list[Condition] = field(default_factory=list)
    # rules (or "rule:key") whose data was readable this round; open alerts of the others are left as they are
    checked: set[str] = field(default_factory=set)


def hhmm(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%H:%M UTC")


def money(x: float | None) -> str:
    if x is None:
        return "-"
    return f"-${abs(x):,.2f}" if x < 0 else f"${x:,.2f}"


def _mg(level: int) -> str:
    return "the direct entry" if level == 0 else f"MG{level}"


def _ladder(lad: dict) -> str:
    return f"Ladder #{lad['id']} {lad['asset']} {str(lad['direction']).upper()}"


def _live(s: StatusFacts | None, now: float) -> StatusFacts | None:
    """The bot's report when it is recent enough to describe the bot right now, else None."""
    return s if s is not None and now - s.received_at <= STATUS_FRESH_S else None


def _threshold(r: Effective) -> float:
    v = r.threshold if r.threshold is not None else BY_KEY[r.rule].default
    return float(v or 0.0)


def evaluate(f: Facts, rules: dict[str, Effective], now: float) -> Result:
    """The conditions of every switched-on rule that hold for this account at `now` (epoch seconds)."""
    res = Result()
    on = {k: _threshold(r) for k, r in rules.items() if r.enabled}
    bot_ok = f.bot_state in ("ok", "none")
    bot = f.bot if f.bot_state == "ok" else None
    s, live = f.status, _live(f.status, now)
    name = f.label

    def add(rule: str, key: str, title: str, body: str, since: float | None = None, min_s: float = 0.0) -> None:
        res.conditions.append(Condition(rule, key, f"{name}: {title}", body, since, min_s))

    if "bot_quiet" in on:
        mins = on["bot_quiet"]
        if bot_ok and (f.signals_ok or bot is None):
            res.checked.add("bot_quiet:activity")
            last = bot.last_activity[0] if bot and bot.last_activity else None
            sig = f.newest_signal
            if bot is not None and sig is not None and st.stale_check(now, last, sig, mins * 60):
                quiet = "never" if last is None else f"for {int((now - last) // 60)} min"
                add("bot_quiet", "activity", "bot quiet",
                    f"The bot has done nothing {quiet} while a signal from its channels has been waiting since "
                    f"{hhmm(sig)}. Check that po-demo is running.")
        res.checked.add("bot_quiet:heartbeat")
        if s is not None and now - s.received_at >= mins * 60:
            add("bot_quiet", "heartbeat", "no report from the bot",
                f"The bot has sent no status report for {int((now - s.received_at) // 60)} min (last at "
                f"{hhmm(s.received_at)}). It may be stopped or unable to reach the dashboard.")

    if "disconnected" in on and not (f.kind == "tournament" and s is not None and s.mode == "dry"):
        res.checked.add("disconnected")
        verified = (live.real_verified if f.kind == "real" else live.demo_verified) if live is not None else False
        if live is not None and not (live.connected and verified):
            mins = on["disconnected"]
            what = ("not connected to Pocket Option" if not live.connected
                    else f"connected, but the {'REAL' if f.kind == 'real' else 'DEMO'} account is not verified")
            add("disconnected", "link", "bot disconnected" if not live.connected
                else ("real account not verified" if f.kind == "real" else "demo not verified"),
                f"The bot reports it is {what}, for at least {mins:g} min. It places no orders until this is fixed.",
                min_s=mins * 60)

    if "halt" in on:
        res.checked.add("halt")
        if f.halt_file or (s is not None and s.halted):
            reason = f" Reason: {s.halt_reason}." if s is not None and s.halt_reason else ""
            add("halt", "halt", "HALT",
                f"The bot stopped trading and wrote a HALT file.{reason} Clear it on the Live page once the cause "
                f"is fixed.")

    running = bot.running if bot else []
    if "deep_mg" in on and bot_ok:
        res.checked.add("deep_mg")
        lv = int(on["deep_mg"])
        for lad in running:
            if lad["status"] == "running" and lad["level"] >= lv:
                nxt = lad.get("next") or {}
                cost = f" The next level would stake {money(nxt.get('stake'))}." if nxt.get("stake") else ""
                add("deep_mg", f"ladder:{lad['id']}", f"ladder at {_mg(lad['level'])}",
                    f"{_ladder(lad)} has reached {_mg(lad['level'])}; {money(lad['staked'])} staked so "
                    f"far, {money(lad['lost'])} lost.{cost}")

    if "long_hold" in on and bot_ok:
        res.checked.add("long_hold")
        mins = on["long_hold"]
        for lad in running:
            h = lad.get("holding")
            if h:
                pay = "unknown" if h["payout_pct"] is None else f"{h['payout_pct']:g}%"
                held = "has started holding" if mins == 0 else f"has been holding for more than {mins:g} min"
                add("long_hold", f"ladder:{lad['id']}", "ladder holding",
                    f"{_ladder(lad)} {held} at {_mg(h['level'])}: the payout is {pay}, under "
                    f"{h['below_pct']:g}%. It continues once the payout is back; you can cancel it on the Live page.",
                    min_s=mins * 60)

    if "daily_stop" in on:
        res.checked.add("daily_stop")
        if s is not None and s.daily_stop:
            day = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
            what = "daily loss stop" if s.daily_stop == "loss_stop" else "daily profit target"
            add("daily_stop", f"{day}:{s.daily_stop}", f"{what} hit",
                f"The {what} stopped new ladders for today (P&L {money(s.daily_pnl)}). New ladders start again "
                f"after 00:00 UTC.")

    if "full_loss" in on and bot_ok:
        res.checked.add("full_loss")
        for lad in bot.recent if bot else []:
            if lad["status"] == "full_loss" and lad["ended_utc"] and now - lad["ended_utc"] <= EVENT_WINDOW_S:
                add("full_loss", f"ladder:{lad['id']}", "full ladder loss",
                    f"{_ladder(lad)} lost every level: {money(lad['pnl'])} over {lad['orders']} orders "
                    f"(biggest stake {money(lad['biggest_stake'])}).")

    if "low_balance" in on and bot_ok:
        res.checked.add("low_balance")
        if live is not None and live.balance is not None:
            bal: float | None = live.balance
        else:
            bal = bot.balance["value"] if bot and bot.balance else None
        limit = on["low_balance"]
        if bal is not None and bal < limit:
            add("low_balance", "balance", "low balance",
                f"The balance is {money(bal)}, under your alert level of {money(limit)}.")

    if "out_of_sync" in on:
        res.checked.add("out_of_sync")
        if live is not None and f.latest_version and live.applied_version != f.latest_version:
            mins = on["out_of_sync"]
            since = live.mismatch_since if live.mismatch_since is not None else live.received_at
            add("out_of_sync", "version", "settings out of sync",
                f"The bot has run another settings version than the newest saved one since {hhmm(since)} (more than "
                f"{mins:g} min). Saved changes do not apply until it picks them up.", since=since, min_s=mins * 60)

    if "tournament_guard" in on and f.kind == "tournament":
        res.checked.add("tournament_guard")
        why = s.tournament_guard if s is not None and s.tournament_guard else None
        if why or f.halt_file or (s is not None and s.halted):
            add("tournament_guard", "guard", "TOURNAMENT GUARD TRIPPED",
                f"The tournament worker stopped itself and will not start again until the HALT file in its data "
                f"directory is removed by hand.{f' Reason: {why}.' if why else ''} Check the Pocket Option account's "
                f"REAL balance and trade history before anything else.")
    return res


RESOLVED = {
    "bot_quiet": "The bot is active again.",
    "disconnected": "The bot is connected and the DEMO account is verified again.",
    "halt": "The HALT is gone; the bot may trade again.",
    "deep_mg": "Ladder #{ref} is no longer that deep (it finished or was stopped).",
    "long_hold": "Ladder #{ref} is no longer holding.",
    "daily_stop": "The daily stop is over (a new UTC day, or the limit changed).",
    "low_balance": "The balance is back at or above your alert level.",
    "out_of_sync": "The bot runs the newest saved settings again.",
    "tournament_guard": "The tournament worker's HALT file is gone.",
}


def resolved_text(rule: str, key: str, label: str) -> tuple[str, str]:
    """Title and body of the 'resolved' alert for a condition that cleared."""
    ref = key.split(":", 1)[1] if key.startswith("ladder:") else key
    body = RESOLVED.get(rule, "This alert has cleared.").format(ref=ref)
    return f"{label}: resolved, {BY_KEY[rule].label.lower()}", body
