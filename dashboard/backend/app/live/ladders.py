"""Per-ladder requests from the Live page, stored as versioned rows in `ladder_controls` and pulled by the bot with
its config (dashboard mode).

Actions: `cancel` ends a scheduled ladder before its first order, or a holding ladder with its losses so far;
`stop_after_level` lets the order in flight run to expiry and places no further level; `continue` undoes
`stop_after_level` while the ladder is still running. Pocket Option has no message to close an open option early
(see docs/OPERATIONS.md), so an order in flight is never cancelled: it always runs to its expiry and is settled.
The bot checks the wanted state only where no order is open and records `cancelled_by_user` / `stopped_by_user`.
Step-up 2FA on a REAL account, like every other control there.
"""
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import clock
from ..models import LadderControl

ACTIONS = ("cancel", "stop_after_level", "continue")
# a ladder can hold for up to 7 days (money hold limit); older requests are about finished ladders
PAYLOAD_WINDOW = timedelta(days=8)


def needs_step_up(kind: str) -> bool:
    return kind != "demo"


def latest(db: Session, account_id: int, since: Any = None) -> dict[int, LadderControl]:
    """{ladder id: newest request row} for the account (optionally only rows created after `since`)."""
    q = select(LadderControl).where(LadderControl.account_id == account_id)
    if since is not None:
        q = q.where(LadderControl.created_at >= since)
    out: dict[int, LadderControl] = {}
    for r in db.scalars(q.order_by(LadderControl.version)):
        out[r.ladder_id] = r
    return out


def payload(db: Session, account_id: int) -> dict[str, Any]:
    """The `ladder_controls` block of the bot config: the newest version and every ladder whose newest request is
    still a stop (cancel or stop_after_level); a `continue` simply drops the ladder from the list."""
    version = db.scalar(select(func.max(LadderControl.version)).where(LadderControl.account_id == account_id)) or 0
    rows = latest(db, account_id, clock.now() - PAYLOAD_WINDOW)
    items = [{"ladder_id": lid, "action": r.action} for lid, r in sorted(rows.items()) if r.action != "continue"]
    return {"version": version, "items": items}


def refusal(action: str, ladder: dict[str, Any], current: str | None) -> str | None:
    """Why `action` cannot apply to this active ladder (a /api/live ladder view), or None when it can."""
    in_flight = ladder.get("order") is not None
    if action == "cancel" and in_flight:
        return ("An order is open. Pocket Option cannot close it early, so it runs to its expiry. Use 'finish this "
                "level then stop' instead.")
    if action == "continue" and current != "stop_after_level":
        return "Nothing to undo: this ladder has no 'finish this level then stop' request."
    if action == current:
        return None
    if current == "cancel" and action != "cancel":
        return "This ladder is already being cancelled."
    return None


def add(db: Session, account_id: int, ladder_id: int, action: str, user_id: int | None,
        step_up_at: Any = None) -> LadderControl:
    """Appends the account's next version. Callers lock the account row first. Does not commit."""
    last = db.scalar(select(func.max(LadderControl.version)).where(LadderControl.account_id == account_id)) or 0
    row = LadderControl(account_id=account_id, version=last + 1, ladder_id=ladder_id, action=action,
                        created_by=user_id, created_at=clock.now(), step_up_at=step_up_at)
    db.add(row)
    db.flush()
    return row
