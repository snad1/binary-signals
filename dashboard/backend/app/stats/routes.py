"""/api/stats: "Start fresh stats" epochs and the period picker (see app.stats.epochs).

Everyone signed in reads the periods of the accounts they may see (scoped like Analytics); only the owner starts or
undoes a fresh start, each with step-up 2FA, audited as stats_epoch_started / stats_epoch_undone.
"""
import re

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from .. import clock
from ..analytics.routes import targets
from ..auth.core import AuthError, audit
from ..auth.deps import DB, ClientInfo, OwnerAuth, UserAuth, check_recent_2fa
from ..models import PoAccount, StatsEpoch
from . import epochs as ep
from .schemas import EpochIn, EpochOut, PeriodsOut

router = APIRouter(prefix="/api/stats", tags=["stats"])

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@router.get("/periods", response_model=PeriodsOut)
def periods(request: Request, auth: UserAuth, db: DB,
            account_id: str | None = Query(None, description="a PO account id, or 'all' for the total")
            ) -> PeriodsOut:
    """The fresh starts in force and the periods to pick from. One account: its own epochs and the all-accounts
    ones. The all-accounts view: the all-accounts ones only (its default figures still start every account at its
    own newest fresh start)."""
    scope, ts = targets(request, auth, account_id)
    if scope == "account":
        aid = ts[0].account_id
        rows = ep.for_account(ep.active(db, [aid]), aid)
    else:
        aid = None
        rows = ep.active(db)
    names = ep.emails(db, rows)
    current = ep.as_dict(rows[-1], names) if rows else None
    return PeriodsOut(scope=scope, account_id=aid, epochs=[ep.as_dict(e, names) for e in rows], current=current,
                      periods=ep.periods(rows), undo=current if auth.user.role == "owner" else None)


def _label(raw: str | None) -> str | None:
    s = (raw or "").strip()
    if _CONTROL.search(s):
        raise AuthError(422, "invalid_label", "The label can not contain control characters.")
    return s[:ep.MAX_LABEL] or None


@router.post("/epochs", response_model=EpochOut, status_code=201)
def start(body: EpochIn, request: Request, auth: OwnerAuth, db: DB, client: ClientInfo) -> EpochOut:
    """Owner only, step-up 2FA: start fresh stats now for one account (or every account with no id). Changes no
    trade data. Audited."""
    label = _label(body.label)
    if body.account_id is not None:
        legacy = request.app.state.settings.po_demo_legacy_account_id
        if body.account_id != legacy and db.get(PoAccount, body.account_id) is None:
            raise AuthError(404, "not_found", "No such Pocket Option account.")
    check_recent_2fa(auth)
    e = StatsEpoch(account_id=body.account_id, started_at=clock.now(), label=label, created_by=auth.user.id)
    db.add(e)
    db.flush()
    audit(db, "stats_epoch_started", client, auth.user.id, epoch=e.id,
          account="all" if body.account_id is None else body.account_id, label=label)
    db.commit()
    return EpochOut(**ep.as_dict(e, {auth.user.id: auth.user.email}))


@router.delete("/epochs/{epoch_id}", response_model=EpochOut)
def undo(epoch_id: int, auth: OwnerAuth, db: DB, client: ClientInfo) -> EpochOut:
    """Owner only, step-up 2FA: undo the newest fresh start of its scope (one account, or every account). Its period
    merges back into the one before; nothing else changes. Audited."""
    e = db.scalar(select(StatsEpoch).where(StatsEpoch.id == epoch_id, StatsEpoch.removed_at.is_(None))
                  .with_for_update())
    if e is None:
        raise AuthError(404, "not_found", "No such fresh start.")
    newest = ep.newest_in_scope(db, e.account_id)
    if newest is None or newest.id != e.id:
        raise AuthError(409, "not_latest", "Only the newest fresh start can be undone. Undo the later one first.")
    check_recent_2fa(auth)
    e.removed_at, e.removed_by = clock.now(), auth.user.id
    audit(db, "stats_epoch_undone", client, auth.user.id, epoch=e.id,
          account="all" if e.account_id is None else e.account_id, label=e.label,
          started_at=e.started_at.isoformat())
    db.commit()
    return EpochOut(**ep.as_dict(e, ep.emails(db, [e])))
