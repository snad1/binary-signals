"""Stats epochs ("Start fresh stats", migration 0016).

An epoch is a point in time from which the dashboard's default figures for an account start: Analytics, the traded
volume panel, the Live page's traded cards, Today and "P&L since fresh start", and the Overview. A ladder belongs to
the period of its entry time (summary.ladder_time), so one running at the reset stays in the period it started in.
Nothing in the bot data changes: earlier ladders stay readable as archive periods and in "All time".

An account's epochs are its own plus the all-accounts ones (account_id NULL), not undone. Only the owner starts or
undoes one (step-up 2FA, audited); undo is allowed for the newest epoch of its own scope only, which merges its period
back into the one before.
"""
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import StatsEpoch, User

MAX_LABEL = 80


def _ts(dt: datetime) -> float:
    return dt.timestamp()


def active(db: Session, account_ids: Iterable[int] | None = None) -> list[StatsEpoch]:
    """Epochs not undone, oldest first: those of the given accounts plus the all-accounts ones (no ids: only the
    all-accounts ones)."""
    q = select(StatsEpoch).where(StatsEpoch.removed_at.is_(None))
    ids = list(account_ids or [])
    q = q.where(or_(StatsEpoch.account_id.is_(None), StatsEpoch.account_id.in_(ids)) if ids
                else StatsEpoch.account_id.is_(None))
    return list(db.scalars(q.order_by(StatsEpoch.started_at, StatsEpoch.id)))


def for_account(epochs: list[StatsEpoch], account_id: int) -> list[StatsEpoch]:
    return [e for e in epochs if e.account_id is None or e.account_id == account_id]


def latest(db: Session, account_ids: Iterable[int]) -> dict[int, StatsEpoch]:
    """account id -> its newest epoch (one query), for the accounts that have one."""
    ids = list(account_ids)
    rows = active(db, ids)
    out: dict[int, StatsEpoch] = {}
    for aid in ids:
        mine = for_account(rows, aid)
        if mine:
            out[aid] = mine[-1]
    return out


def starts(app: Any, account_ids: Iterable[int]) -> dict[int, StatsEpoch]:
    """latest() through the app's sessionmaker; empty without Postgres (the single-bot setup has no epochs)."""
    maker = app.state.sessionmaker
    if maker is None:
        return {}
    with maker() as db:
        return latest(db, account_ids)


def as_dict(e: StatsEpoch | None, emails: dict[int, str] | None = None) -> dict | None:
    if e is None:
        return None
    return {"id": e.id, "account_id": e.account_id, "started_at": _ts(e.started_at), "label": e.label,
            "created_by": (emails or {}).get(e.created_by) if e.created_by is not None else None}


def emails(db: Session, epochs: Iterable[StatsEpoch]) -> dict[int, str]:
    ids = {e.created_by for e in epochs if e.created_by is not None}
    return dict(db.execute(select(User.id, User.email).where(User.id.in_(ids))).all()) if ids else {}


def _day(ts: float, with_time: bool) -> str:
    d = datetime.fromtimestamp(ts, UTC)
    return f"{d.day} {d:%b %Y}" + (f" {d:%H:%M} UTC" if with_time else "")


def periods(epochs: list[StatsEpoch]) -> list[dict]:
    """The period picker: Current (from the newest epoch), each archive period between two epochs (newest first,
    named after the epoch that opened it), the period before the first epoch, then All time. Without any epoch only
    Current, which then is all time. `start`/`end` are UTC epoch seconds, `end` exclusive, None = open."""
    if not epochs:
        return [{"key": "current", "kind": "current", "label": "Current (all time, no fresh start yet)", "start": None,
                 "end": None, "epoch_id": None, "epoch_label": None}]
    ts = [_ts(e.started_at) for e in epochs]
    days = [datetime.fromtimestamp(t, UTC).date() for t in ts]
    name = [_day(t, days.count(d) > 1) for t, d in zip(ts, days, strict=True)]

    def tag(e: StatsEpoch) -> str:
        return f" {e.label}" if e.label else ""

    rows: list[dict] = [{"key": "current", "kind": "current", "label": f"Current (since {name[-1]}){tag(epochs[-1])}",
                         "start": ts[-1], "end": None, "epoch_id": epochs[-1].id, "epoch_label": epochs[-1].label}]
    for i in range(len(epochs) - 2, -1, -1):
        rows.append({"key": f"epoch-{epochs[i].id}", "kind": "archive",
                     "label": f"Archive: {name[i]} to {name[i + 1]}{tag(epochs[i])}", "start": ts[i], "end": ts[i + 1],
                     "epoch_id": epochs[i].id, "epoch_label": epochs[i].label})
    rows.append({"key": "before", "kind": "archive", "label": f"Archive: until {name[0]}", "start": None,
                 "end": ts[0], "epoch_id": None, "epoch_label": None})
    rows.append({"key": "all", "kind": "all", "label": "All time", "start": None, "end": None, "epoch_id": None,
                 "epoch_label": None})
    return rows


def newest_in_scope(db: Session, account_id: int | None) -> StatsEpoch | None:
    """The newest epoch not undone with exactly this scope (one account, or all accounts for None)."""
    q = select(StatsEpoch).where(StatsEpoch.removed_at.is_(None))
    q = q.where(StatsEpoch.account_id.is_(None) if account_id is None else StatsEpoch.account_id == account_id)
    return db.scalar(q.order_by(StatsEpoch.started_at.desc(), StatsEpoch.id.desc()).limit(1))
