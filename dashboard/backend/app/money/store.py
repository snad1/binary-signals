"""Reading and writing money settings versions. Callers lock the PO account row first, so two saves of one account
cannot pick the same next version (the unique (account_id, version) constraint backs this up)."""
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import clock
from ..models import MoneySettings
from . import rules


def latest(db: Session, account_id: int) -> MoneySettings | None:
    return db.scalar(select(MoneySettings).where(MoneySettings.account_id == account_id)
                     .order_by(MoneySettings.version.desc()).limit(1))


def current_values(row: MoneySettings | None) -> dict[str, Any]:
    """The saved set, or the defaults when nothing was saved. Keys added later fall back to their default."""
    if row is None:
        return rules.defaults()
    return {**rules.defaults(), **{k: v for k, v in row.data.items() if k in rules.KEYS}}


def add_version(db: Session, account_id: int, old: dict[str, Any], new: dict[str, Any], user_id: int | None,
                source: str) -> MoneySettings:
    """Appends the next version with the full value set and the changed keys. Does not commit."""
    last = db.scalar(select(func.max(MoneySettings.version)).where(MoneySettings.account_id == account_id)) or 0
    row = MoneySettings(account_id=account_id, version=last + 1, data=new,
                        changed=[d["key"] for d in rules.diff(old, new)], source=source, created_by=user_id,
                        created_at=clock.now())
    db.add(row)
    db.flush()
    return row
