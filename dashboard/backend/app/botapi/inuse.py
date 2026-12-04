"""Which bots are using a Pocket Option session right now (Epic 8 phase B).

Pocket Option allows one socket per session: a second login with the same session (another worker, or a dashboard
"Test connection") knocks the first one off. A session counts as in use when a bot that runs an account holding it
reported "connected" within the last IN_USE_S seconds.
"""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..models import BotStatus, PoAccount

# the bot reports every 30 s; the Live page calls a report older than this stale too
IN_USE_S = 120.0


def session_in_use(db: Session, fingerprint: str | None, exclude: int | None = None) -> int | None:
    """The id of an account (other than `exclude`) whose bot is connected on this session now, else None."""
    if not fingerprint:
        return None
    q = (select(PoAccount.id).join(BotStatus, BotStatus.account_id == PoAccount.id)
         .where(PoAccount.session_fingerprint == fingerprint, BotStatus.connected.is_(True),
                BotStatus.received_at >= clock.now() - timedelta(seconds=IN_USE_S))
         .order_by(PoAccount.id).limit(1))
    if exclude is not None:
        q = q.where(PoAccount.id != exclude)
    return db.scalar(q)


def duplicates(db: Session) -> dict[int, int]:
    """{account id: lower account id holding the same session} among switched-on accounts. The supervisor never
    runs both; the Live page shows why one of them is not running."""
    out: dict[int, int] = {}
    first: dict[str, int] = {}
    rows = db.execute(select(PoAccount.id, PoAccount.session_fingerprint)
                      .where(PoAccount.enabled.is_(True), PoAccount.session_fingerprint.is_not(None))
                      .order_by(PoAccount.id))
    for aid, fp in rows:
        if fp in first:
            out[aid] = first[fp]
        else:
            first[fp] = aid
    return out
