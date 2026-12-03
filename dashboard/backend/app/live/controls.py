"""Desired bot control state per PO account (Epic 6), stored as versioned rows in `bot_controls`.

The bot reads the newest row when it runs in dashboard mode (Epic 8) and reports which version it applied; in file
mode nothing reaches it. Rules: pausing or stopping after the current ladders lowers risk and
needs a normal session on a DEMO account; resuming and clearing a HALT need step-up 2FA; on a REAL account every
action needs step-up 2FA.
"""
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import clock
from ..models import BotControl

ACTIONS = ("pause", "resume", "stop_after_current", "clear_halt")
STEP_UP_ALWAYS = frozenset({"resume", "clear_halt"})
DEFAULT = {"new_ladders": "allowed", "stop_after_current": False, "halt_clear_requested_at": None}


def needs_step_up(action: str, kind: str) -> bool:
    return kind == "real" or action in STEP_UP_ALWAYS


def latest(db: Session, account_id: int) -> BotControl | None:
    return db.scalar(select(BotControl).where(BotControl.account_id == account_id)
                     .order_by(BotControl.version.desc()).limit(1))


def state(row: BotControl | None) -> dict[str, Any]:
    if row is None:
        return dict(DEFAULT)
    return {"new_ladders": row.new_ladders, "stop_after_current": row.stop_after_current,
            "halt_clear_requested_at": row.halt_clear_requested_at}


def apply(current: dict[str, Any], action: str) -> dict[str, Any]:
    """The state after `action`. Stopping after the current ladders also stops new ones; resuming undoes both;
    a clear-HALT request leaves the pause state alone and is stamped with the time it was asked for."""
    new = dict(current)
    if action == "pause":
        new["new_ladders"] = "paused"
    elif action == "stop_after_current":
        new["new_ladders"], new["stop_after_current"] = "paused", True
    elif action == "resume":
        new["new_ladders"], new["stop_after_current"] = "allowed", False
    elif action == "clear_halt":
        new["halt_clear_requested_at"] = clock.now()
    else:
        raise ValueError(action)
    return new


def is_noop(current: dict[str, Any], new: dict[str, Any], action: str) -> bool:
    """Pausing a paused bot (and the like) writes nothing; every clear-HALT request is recorded."""
    return action != "clear_halt" and new == current


def add_version(db: Session, account_id: int, action: str, new: dict[str, Any], user_id: int | None,
                step_up_at: Any = None) -> BotControl:
    """Appends the next version. Callers lock the account row first. Does not commit. `step_up_at` is the 2FA time
    of a request that needed step-up; the bot only clears a HALT for such a request."""
    last = db.scalar(select(func.max(BotControl.version)).where(BotControl.account_id == account_id)) or 0
    row = BotControl(account_id=account_id, version=last + 1, action=action, new_ladders=new["new_ladders"],
                     stop_after_current=new["stop_after_current"],
                     halt_clear_requested_at=new["halt_clear_requested_at"], created_by=user_id,
                     created_at=clock.now(), step_up_at=step_up_at)
    db.add(row)
    db.flush()
    return row
