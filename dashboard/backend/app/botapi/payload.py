"""The config payload the bot pulls, and its version.

Built from the same functions as the exports (`account_channel_map` for channels, `money.store.current_values` for
the money settings), so what the bot runs is exactly what the Channels and Money pages show. The format is checked
on the bot side by po_demo.dashboard.parse_config; keep the two in step.
"""
import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..accounts import real, tournament
from ..channels.routes import account_channel_map, account_instant_channels, account_reversed_channels
from ..live import controls, ladders
from ..models import BotControl, PoAccount
from ..money import store as money_store

SCHEMA = 1


def _halt_clear(db: Session, account_id: int, requested_at: Any) -> dict[str, Any] | None:
    """The pending clear-HALT request, with whether the request that set it was confirmed with 2FA."""
    if requested_at is None:
        return None
    row = db.scalar(select(BotControl).where(BotControl.account_id == account_id, BotControl.action == "clear_halt")
                    .order_by(BotControl.version.desc()).limit(1))
    confirmed = bool(row is not None and row.step_up_at is not None and row.halt_clear_requested_at == requested_at)
    return {"requested_at": requested_at.timestamp(), "step_up_confirmed": confirmed}


def version_of(content: dict[str, Any]) -> str:
    """A short content hash: the same settings always give the same version, any change gives a new one."""
    raw = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def build_config(db: Session, account: PoAccount) -> dict[str, Any]:
    """The full payload for one account: channels it trades (and, for a demo or opted-in real account with any on,
    the reversed and the instant ones), the newest money settings, the controls, the per-ladder requests from the
    Live page, a REAL account's opt-in (`real`, po_demo.dashboard.parse_real_config), a version."""
    money_row = money_store.latest(db, account.id)
    ctl_row = controls.latest(db, account.id)
    st = controls.state(ctl_row)
    content = {
        "schema": SCHEMA,
        "account": {"id": account.id, "kind": account.kind, "enabled": account.enabled, "label": account.label},
        "channels": account_channel_map(db, account.id),
        "money": {"version": money_row.version if money_row else 0,
                  "values": money_store.current_values(money_row)},
        "controls": {"version": ctl_row.version if ctl_row else 0, "new_ladders": st["new_ladders"],
                     "stop_after_current": st["stop_after_current"],
                     "halt_clear": _halt_clear(db, account.id, st["halt_clear_requested_at"])},
        "ladder_controls": ladders.payload(db, account.id),
    }
    t = tournament.payload(db, account)
    if t is not None:
        content["tournament"] = t
    r = real.payload(db, account)
    if r is not None:
        content["real"] = r
    if account.kind == "demo" or (account.kind == real.KIND and real.is_on(db, account)):
        # only when one is on, so the version (and the bot's applied config) of every other account is unchanged;
        # a REAL account only while its owner opted in, like the Reverse and Instant switches in the dashboard
        reversed_channels = account_reversed_channels(db, account.id)
        if reversed_channels:
            content["reversed_channels"] = reversed_channels
        instant_channels = account_instant_channels(db, account.id)
        if instant_channels:
            content["instant_channels"] = instant_channels
    return {**content, "version": version_of(content)}
