"""/api/live: the demo bot's live view and the desired control state per PO account (Epic 6), plus the bots' own
status reports (Epic 8).

Since Epic 8 phase B every account has its own bot (a supervisor worker) and its own database, so everything here
is per account and scoped: the owner sees and controls every account, a user only their own (another user's account
answers 404). Bot data comes from a separate po_demo.db snapshot per account refreshed at most every
LIVE_SNAPSHOT_MAX_AGE_S (10 s); the summary keeps its own 60 s copies. The newest signal time comes from the regular
signals.db snapshot. Controls are recorded in Postgres only; a bot in dashboard mode pulls them (app/botapi).
"""
import time

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import case, select
from sqlalchemy.orm import Session, aliased

from .. import clock
from ..accounts import real
from ..auth.core import AuthError, audit
from ..auth.deps import DB, Auth, ClientInfo, UserAuth, check_recent_2fa, owned
from ..botapi.inuse import duplicates
from ..botapi.payload import build_config
from ..models import BotControl, BotStatus, LadderControl, PoAccount, TournamentSettings, User
from ..money import store as money_store
from ..snapshot import Snapshot, SourceUnavailable
from ..stats import epochs as stats_epochs
from . import controls, ladders
from . import status as st
from .data import account_db_path, belongs_to, copied_chats, resolve
from .schemas import (
    AccountControl,
    BotLink,
    ControlIn,
    ControlState,
    ControlVersion,
    LadderControlIn,
    LadderControlState,
    LiveOut,
    RealInfo,
    TournamentInfo,
)

router = APIRouter(prefix="/api/live", tags=["live"])
# the bot reports every 30 s; two missed reports plus slack means it is not running or cannot reach the dashboard
HEARTBEAT_STALE_S = 120.0
# Snad: warn when the bot runs another config than the newest saved one for more than 2 minutes
MISMATCH_WARN_S = 120.0


def _ladder_state(db: Session, r: LadderControl) -> LadderControlState:
    return LadderControlState(ladder_id=r.ladder_id, action=r.action, version=r.version, created_at=r.created_at,
                              created_by=_email(db, r.created_by), applied=r.applied_at is not None)


def _with_controls(db: Session, account_id: int, body: dict) -> dict:
    """Each running or scheduled ladder with its newest Live page request (none after a `continue`)."""
    rows = ladders.latest(db, account_id)
    for lad in body["running"]:
        r = rows.get(lad["id"])
        lad["control"] = _ladder_state(db, r) if r is not None and r.action != "continue" else None
    return body


@router.get("", response_model=LiveOut)
def live(request: Request, auth: UserAuth,
         account_id: int | None = Query(None, description="PO account; the owner sees all, a user their own")
         ) -> LiveOut:
    """Bot status, running and scheduled ladders, the last finished ones, for one account. The stale check looks
    at the channels switched on for the account when its bot runs on dashboard settings, else at the chats the bot
    has seen (file mode)."""
    settings = request.app.state.settings
    target = resolve(request, auth, account_id)
    sig: Snapshot = request.app.state.signals
    try:
        sig_path = sig.get()
    except SourceUnavailable:
        sig_path = None
    stale_s, now = settings.live_stale_after_min * 60.0, time.time()
    if target.path is None:
        return LiveOut(**st.empty(stale_s, now), account_id=target.account_id, has_data=False, data_as_of=None,
                       signals_as_of=None, max_age_s=settings.live_snapshot_max_age_s)
    po: Snapshot = request.app.state.po_live_accounts.for_path(target.account_id, target.path)
    try:
        po_path = po.get()
    except SourceUnavailable:
        raise HTTPException(503, "The bot data is not readable right now; see /api/health") from None
    if not belongs_to(po_path, target.account_id, settings):
        return LiveOut(**st.empty(stale_s, now), account_id=target.account_id, has_data=False, data_as_of=None,
                       signals_as_of=None, max_age_s=po.max_age_s)
    maker = request.app.state.sessionmaker
    if maker is None:   # no Postgres (single-bot setup): file-mode stale check, no ladder requests
        body = st.build(po_path, sig_path, st.halted(target.path), stale_s, now=now)
    else:
        with maker() as db:
            acc = db.get(PoAccount, target.account_id)
            depth = (money_store.current_values(money_store.latest(db, acc.id))["max_level"]
                     if acc is not None and acc.kind in ("tournament", real.KIND) else st.BOT_MAX_LEVEL)
            fresh = stats_epochs.latest(db, [target.account_id]).get(target.account_id)
            body = st.build(po_path, sig_path, st.halted(target.path), stale_s, now=now,
                            copied=copied_chats(db, target.account_id), max_level=depth,
                            epoch=stats_epochs.as_dict(fresh))
            body = _with_controls(db, target.account_id, body)
    return LiveOut(**body, account_id=target.account_id, has_data=True, data_as_of=po.status().snapshot_at,
                   signals_as_of=sig.status().snapshot_at if sig_path else None, max_age_s=po.max_age_s)


def _email(db: Session, user_id: int | None) -> str | None:
    return db.scalar(select(User.email).where(User.id == user_id)) if user_id is not None else None


def _bot_link(db: Session, a: PoAccount) -> BotLink | None:
    """The bot's last report with the newest config version. A version mismatch counts from when it was first
    reported, or from the last report when the config changed after it; it warns after MISMATCH_WARN_S."""
    row = db.get(BotStatus, a.id)
    if row is None:
        return None
    now = clock.now()
    latest = build_config(db, a)
    in_sync = row.applied_version == latest["version"]
    since = None if in_sync else (row.mismatch_since or row.received_at)
    age = max(0.0, (now - row.received_at).total_seconds())
    money = latest["money"]["values"]
    return BotLink(
        received_at=row.received_at, heartbeat_age_s=age, heartbeat_stale=age > HEARTBEAT_STALE_S,
        connected=row.connected, demo_verified=row.demo_verified, balance=row.balance, state=row.state,
        source=row.source, halted=row.halted, halt_reason=row.halt_reason, applied_version=row.applied_version,
        latest_version=latest["version"], in_sync=in_sync, mismatch_since=since,
        version_warning=since is not None and (now - since).total_seconds() > MISMATCH_WARN_S,
        applied_money_version=row.applied_money_version, latest_money_version=latest["money"]["version"],
        applied_control_version=row.applied_control_version, running=row.running, scheduled=row.scheduled,
        note=row.note, bot_version=row.bot_version, daily_pnl=row.daily_pnl, daily_stop=row.daily_stop,
        daily_loss_stop=money.get("daily_loss_stop"), daily_profit_target=money.get("daily_profit_target"),
        mode=row.mode, tournament_guard=row.tournament_guard)


def _tournament(db: Session, a: PoAccount) -> TournamentInfo | None:
    if a.kind != "tournament":
        return None
    row = db.get(TournamentSettings, a.id)
    if row is None:
        return None
    return TournamentInfo(name=row.name, ref=row.ref, start_balance=row.start_balance, max_stake=row.max_stake)


def _real(db: Session, a: PoAccount) -> RealInfo | None:
    """The opt-in from the dashboard, with the real worker's newest report (verified, refusal, today's P&L)."""
    if a.kind != real.KIND:
        return None
    r = real.row(db, a)
    out = RealInfo(opted_in=real.is_on(db, a), opt_in_id=r.opt_in_id if r else 0,
                   off_reason=r.off_reason if r else None)
    st_row = db.get(BotStatus, a.id)
    rep = st_row.real if st_row is not None and isinstance(st_row.real, dict) else None
    if rep is not None:
        for k in ("verified", "today_pnl", "refusal"):
            setattr(out, k, rep.get(k))
        out.reported_at = st_row.received_at
    return out


def _out(db: Session, a: PoAccount, email: str, dups: dict[int, int] | None = None,
         has_data: bool | None = None) -> AccountControl:
    row = controls.latest(db, a.id)
    ok = bool(a.last_test_ok)
    dups = duplicates(db) if dups is None else dups
    return AccountControl(
        account_id=a.id, label=a.label, kind=a.kind, enabled=a.enabled, user_email=email,
        balance=a.last_test_balance if ok else None, balance_at=a.last_test_at if ok else None,
        version=row.version if row else 0, state=ControlState(**controls.state(row)),
        updated_at=row.created_at if row else None, updated_by=_email(db, row.created_by) if row else None,
        applied_at=row.applied_at if row else None, bot=_bot_link(db, a), duplicate_of=dups.get(a.id),
        has_data=has_data, tournament=_tournament(db, a), unit="T" if a.kind == "tournament" else "$",
        real=_real(db, a))


def _load(db: Session, auth: Auth, account_id: int, lock: bool = False) -> tuple[PoAccount, str]:
    """The account with its owner's email, or 404 (also for another user's account, so ids reveal nothing)."""
    q = owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id)
              .where(PoAccount.id == account_id), PoAccount, auth.user)
    row = db.execute(q.with_for_update(of=PoAccount) if lock else q).first()
    if row is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    return row[0], row[1]


@router.get("/accounts", response_model=list[AccountControl])
def accounts(request: Request, auth: UserAuth, db: DB) -> list[AccountControl]:
    """The caller's PO accounts (the owner: every account, the owner's own first) with the desired control state
    and the bot's last report: one row per account on the Live page."""
    settings = request.app.state.settings
    mine = case((PoAccount.user_id == auth.user.id, 0), else_=1)
    rows = db.execute(owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id), PoAccount,
                            auth.user).order_by(mine, PoAccount.id)).all()
    dups = duplicates(db)
    return [_out(db, a, email, dups, account_db_path(settings, a.id) is not None) for a, email in rows]


def _plain(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


@router.post("/accounts/{account_id}/control", response_model=AccountControl)
def set_control(account_id: int, body: ControlIn, request: Request, auth: UserAuth, db: DB,
                client: ClientInfo) -> AccountControl:
    """Records a pause / resume / stop-after-current / clear-HALT request as the account's next version (own
    accounts; the owner any). Step-up 2FA for resume and clear-HALT, and for every action on a REAL account.
    Repeating the current state writes nothing."""
    a, email = _load(db, auth, account_id, lock=True)
    step_up_at = None
    if controls.needs_step_up(body.action, a.kind):
        check_recent_2fa(auth)
        step_up_at = auth.session.last_2fa_at
    last = controls.latest(db, a.id)
    old = controls.state(last)
    new = controls.apply(old, body.action)
    if controls.is_noop(old, new, body.action):
        return _out(db, a, email)
    row = controls.add_version(db, a.id, body.action, new, auth.user.id, step_up_at)
    path = account_db_path(request.app.state.settings, a.id)
    halt_present = bool(path) and st.halted(path)
    audit(db, f"bot_control_{body.action}", client, auth.user.id, account=a.id, kind=a.kind, account_user=a.user_id,
          version=row.version, halt_file_present=halt_present,
          before={k: _plain(v) for k, v in old.items()}, after={k: _plain(v) for k, v in new.items()})
    db.commit()
    return _out(db, a, email)


@router.get("/accounts/{account_id}/history", response_model=list[ControlVersion])
def history(account_id: int, auth: UserAuth, db: DB, limit: int = Query(100, ge=1, le=500),
            before: int | None = Query(None, ge=1)) -> list[ControlVersion]:
    """Recorded control requests, newest first, `limit` at a time; page with `before=<smallest version seen>`."""
    a, _ = _load(db, auth, account_id)
    by = aliased(User)
    q = (select(BotControl, by.email).outerjoin(by, by.id == BotControl.created_by)
         .where(BotControl.account_id == a.id))
    if before is not None:
        q = q.where(BotControl.version < before)
    rows = db.execute(q.order_by(BotControl.version.desc()).limit(limit)).all()
    return [ControlVersion(version=r.version, action=r.action, state=ControlState(**controls.state(r)),
                           created_at=r.created_at, created_by=email, applied_at=r.applied_at) for r, email in rows]

@router.post("/accounts/{account_id}/ladders/{ladder_id}/control", response_model=LadderControlState)
def ladder_control(account_id: int, ladder_id: int, body: LadderControlIn, request: Request, auth: UserAuth, db: DB,
                   client: ClientInfo) -> LadderControlState:
    """Records a request about one running or scheduled ladder (own accounts; the owner any): cancel, finish this
    level then stop, or continue. Step-up 2FA on a REAL account. The ladder must be active in the bot's newest data
    (409 `ladder_not_active` otherwise); an open order is never cancelled (409 `order_open`). Repeating the newest
    request writes nothing. The bot applies it within its poll interval."""
    a, _ = _load(db, auth, account_id, lock=True)
    if a.kind == "tournament":
        raise AuthError(409, "not_supported", "A tournament dry run only replays the demo account's ladders; "
                                              "control the demo ladder instead.")
    step_up_at = None
    if ladders.needs_step_up(a.kind):
        check_recent_2fa(auth)
        step_up_at = auth.session.last_2fa_at
    settings = request.app.state.settings
    path = account_db_path(settings, a.id)
    if path is None:
        raise AuthError(409, "ladder_not_active", "This ladder is not running or scheduled any more.")
    po: Snapshot = request.app.state.po_live_accounts.for_path(a.id, path)
    try:
        copy = po.get()
    except SourceUnavailable:
        raise HTTPException(503, "The bot data is not readable right now; see /api/health") from None
    if not belongs_to(copy, a.id, settings):
        raise AuthError(409, "ladder_not_active", "This ladder is not running or scheduled any more.")
    view = next((x for x in st.read_bot(copy, time.time()).running if x["id"] == ladder_id), None)
    if view is None:
        raise AuthError(409, "ladder_not_active", "This ladder is not running or scheduled any more.")
    current_row = ladders.latest(db, a.id).get(ladder_id)
    current = current_row.action if current_row is not None and current_row.action != "continue" else None
    why = ladders.refusal(body.action, view, current)
    if why is not None:
        code = "order_open" if body.action == "cancel" and view.get("order") else "not_allowed"
        raise AuthError(409, code, why)
    if current_row is not None and current_row.action == body.action:
        return _ladder_state(db, current_row)
    row = ladders.add(db, a.id, ladder_id, body.action, auth.user.id, step_up_at)
    audit(db, f"ladder_control_{body.action}", client, auth.user.id, account=a.id, kind=a.kind,
          account_user=a.user_id, ladder=ladder_id, version=row.version, ladder_status=view["status"],
          level=view["level"], holding=view["holding"] is not None, order_open=view["order"] is not None)
    db.commit()
    return _ladder_state(db, row)
