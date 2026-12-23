"""/internal/bot: the demo bot pulls its config and pushes its status (Epic 8 phase A); supervisor workers also fetch
their account's session, and the supervisor lists the accounts and gets worker tokens (phase B).

Only the internal app (app/botapi/app.py, loopback port) mounts this router. Every call carries
`Authorization: Bearer <bot token>`; the token is looked up by its SHA-256 and must belong to the account in the
path (another account answers 403 `wrong_account`). A worker token has the same rights as the account's bot token;
the supervisor token reaches only the /supervisor routes. No cookies, no browser: CSRF does not apply.
"""
import json
import math
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update

from .. import clock
from ..accounts import real
from ..auth.core import AuthError, audit
from ..auth.deps import DB
from ..models import (
    BotControl,
    BotStatus,
    BotToken,
    LadderControl,
    PoAccount,
    SupervisorToken,
    WorkerToken,
)
from . import tokens
from .inuse import session_in_use
from .payload import build_config

router = APIRouter(prefix="/internal/bot", tags=["bot"])


def bot_auth(request: Request, account_id: int, db: DB) -> PoAccount:
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(401, "bot_token_missing", "A bot token is required.")
    row: BotToken | WorkerToken | None = tokens.find(db, token.strip())
    if row is None:
        raise AuthError(401, "bot_token_invalid", "This bot token is not valid.")
    if row.account_id != account_id:
        raise AuthError(403, "wrong_account", "This bot token belongs to another account.")
    account = db.get(PoAccount, account_id)
    if account is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    request.state.bot_token_kind = "worker" if isinstance(row, WorkerToken) else "bot"
    now = clock.now()
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() >= 60:
        row.last_used_at = now
        db.commit()
    return account


BotAccount = Annotated[PoAccount, Depends(bot_auth)]


class RealStatusIn(BaseModel):
    """The real-money worker's report (po_demo/real.py status_body). Unknown keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    verified: bool = False
    opted_in: bool = False
    opt_in_id: int | None = Field(None, ge=0)
    refusal: str | None = Field(None, max_length=300)
    today_pnl: float | None = None

    @field_validator("today_pnl")
    @classmethod
    def _finite(cls, v: float | None) -> float | None:
        if v is not None and not math.isfinite(v):
            raise ValueError("must be a finite number")
        return v


class StatusIn(BaseModel):
    """What the bot reports. Unknown keys are ignored so a newer bot can report more."""

    model_config = ConfigDict(extra="ignore")

    heartbeat_utc: float | None = None
    connected: bool
    demo_verified: bool
    balance: float | None = None
    applied_version: str | None = Field(None, max_length=64, pattern=r"^[0-9a-f]{8,64}$")
    applied_money_version: int | None = Field(None, ge=0)
    applied_control_version: int | None = Field(None, ge=0)
    applied_ladder_control_version: int | None = Field(None, ge=0)
    state: Literal["running", "paused", "stopping", "stopped", "disabled", "halted"]
    source: Literal["dashboard", "cache", "file"]
    halted: bool = False
    halt_reason: str | None = Field(None, max_length=300)
    running: int | None = Field(None, ge=0)
    scheduled: int | None = Field(None, ge=0)
    note: str | None = Field(None, max_length=300)
    bot_version: str | None = Field(None, max_length=32)
    daily_pnl: float | None = None
    daily_stop: Literal["loss_stop", "profit_target"] | None = None
    # tournament workers only
    mode: Literal["dry", "live", "real"] | None = None
    tournament_guard: str | None = Field(None, max_length=300)
    # real-money workers only
    real: RealStatusIn | None = None

    @field_validator("heartbeat_utc", "balance", "daily_pnl")
    @classmethod
    def _finite(cls, v: float | None) -> float | None:
        if v is not None and not math.isfinite(v):
            raise ValueError("must be a finite number")
        return v


class StatusOut(BaseModel):
    ok: bool
    latest_version: str
    received_at: datetime


@router.get("/accounts/{account_id}/config")
def config(account_id: int, request: Request, account: BotAccount, db: DB) -> Response:
    """The account's channels, money settings and controls with a content version (also the ETag; a matching
    If-None-Match answers 304)."""
    body = build_config(db, account)
    etag = f'"{body["version"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(json.dumps(body), media_type="application/json",
                    headers={"ETag": etag, "Cache-Control": "no-store"})


@router.post("/accounts/{account_id}/status", response_model=StatusOut)
def status(account_id: int, body: StatusIn, account: BotAccount, db: DB) -> StatusOut:
    """Store the bot's report (one row per account) and stamp `applied_at` on the control version it applied."""
    now = clock.now()
    latest = build_config(db, account)["version"]
    row = db.get(BotStatus, account.id, with_for_update=True)
    previous = row.received_at if row is not None else None
    if row is None:
        row = BotStatus(account_id=account.id)
        db.add(row)
    in_sync = body.applied_version == latest
    # a mismatch that is new since the last (in sync) report began after that report, not now
    mismatch_since = None if in_sync else (row.mismatch_since or previous or now)
    for k, v in body.model_dump(exclude={"applied_ladder_control_version"}).items():
        setattr(row, k, v)
    if account.kind != "real":
        row.real = None
    row.received_at, row.mismatch_since = now, mismatch_since
    if body.applied_control_version:
        db.execute(update(BotControl).where(BotControl.account_id == account.id,
                                            BotControl.version == body.applied_control_version,
                                            BotControl.applied_at.is_(None)).values(applied_at=now))
    if body.applied_ladder_control_version:
        db.execute(update(LadderControl).where(LadderControl.account_id == account.id,
                                               LadderControl.version <= body.applied_ladder_control_version,
                                               LadderControl.applied_at.is_(None)).values(applied_at=now))
    db.commit()
    return StatusOut(ok=True, latest_version=latest, received_at=now)


NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


@router.get("/accounts/{account_id}/session")
def session(account_id: int, request: Request, account: BotAccount, db: DB) -> Response:
    """The account's session frame, decrypted for its own bot or worker token only (Epic 8 phase B). Refused for a
    REAL account unless its owner opted in to real trading (docs/REAL_TRADING.md), for a switched-off account, one
    without a session, and while another account's bot is connected on the same session (one socket per session).
    Never cached (no-store), never logged; every hand-out is audited (without the frame)."""
    box = request.app.state.po_box
    if box is None:
        raise AuthError(503, "session_unavailable", "The bot API cannot decrypt sessions: DASHBOARD_SECRET_KEY is "
                                                    "not set for it.")
    if account.kind == "real":
        if not real.is_on(db, account):
            raise AuthError(403, "real_refused", "This is a REAL account and real trading is not opted in: the bot "
                                                 "never gets its session.")
    elif account.kind != "demo":
        raise AuthError(403, "real_refused", "This account is not a DEMO account: the bot never gets its session.")
    if not account.enabled:
        raise AuthError(409, "disabled", "This account is switched off.")
    if account.session_enc is None:
        raise AuthError(409, "no_session", "This account has no session.")
    if session_in_use(db, account.session_fingerprint, exclude=account.id) is not None:
        raise AuthError(409, "duplicate_session", "Another account's bot is connected on the same session.")
    frame = box.decrypt(account.session_enc)
    audit(db, "bot_session_fetched", None, None, account=account.id, kind=account.kind, account_user=account.user_id,
          via=request.state.bot_token_kind)
    db.commit()
    return Response(json.dumps({"frame": frame, "fingerprint": account.session_fingerprint}),
                    media_type="application/json", headers=NO_STORE)


def supervisor_auth(request: Request, db: DB) -> SupervisorToken:
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(401, "bot_token_missing", "A supervisor token is required.")
    row = tokens.find_supervisor(db, token.strip())
    if row is None:
        raise AuthError(401, "bot_token_invalid", "This supervisor token is not valid.")
    now = clock.now()
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() >= 60:
        row.last_used_at = now
        db.commit()
    return row


Supervisor = Annotated[SupervisorToken, Depends(supervisor_auth)]


class SupervisorAccount(BaseModel):
    id: int
    kind: str
    enabled: bool
    has_session: bool
    session_fingerprint: str | None
    # REAL accounts: true only while the owner's opt-in is on
    real_trading: bool = False


class SupervisorAccounts(BaseModel):
    accounts: list[SupervisorAccount]


@router.get("/supervisor/accounts", response_model=SupervisorAccounts)
def supervisor_accounts(_: Supervisor, db: DB) -> SupervisorAccounts:
    """Every PO account with what the supervisor needs to decide which to run: kind, switch, whether it has a
    session and its fingerprint (a SHA-256, never the session), and for a REAL account whether it is opted in."""
    rows = db.scalars(select(PoAccount).order_by(PoAccount.id)).all()
    return SupervisorAccounts(accounts=[SupervisorAccount(
        id=a.id, kind=a.kind, enabled=a.enabled, has_session=a.session_enc is not None,
        session_fingerprint=a.session_fingerprint if a.session_enc is not None else None,
        real_trading=real.is_on(db, a)) for a in rows])


@router.post("/supervisor/accounts/{account_id}/worker-token")
def worker_token(account_id: int, _: Supervisor, db: DB) -> Response:
    """A fresh worker token for a switched-on DEMO account with a session, or a REAL one whose owner opted in to real
    trading (the previous one stops working). Other REAL accounts are refused. Audited without the token."""
    account = db.get(PoAccount, account_id, with_for_update=True)
    if account is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    if account.kind == "real":
        if not real.is_on(db, account):
            raise AuthError(403, "real_refused", "This is a REAL account and real trading is not opted in.")
    elif account.kind != "demo":
        raise AuthError(403, "real_refused", "This account is not a DEMO account: the demo bot never runs it.")
    if not account.enabled:
        raise AuthError(409, "disabled", "This account is switched off.")
    if account.session_enc is None:
        raise AuthError(409, "no_session", "This account has no session.")
    token = tokens.issue_worker(db, account)
    audit(db, "worker_token_issued", None, None, account=account.id, kind=account.kind, account_user=account.user_id)
    db.commit()
    return Response(json.dumps({"token": token}), media_type="application/json", headers=NO_STORE)


@router.post("/supervisor/accounts/{account_id}/tournament-token")
def tournament_token(account_id: int, _: Supervisor, db: DB) -> Response:
    """A fresh worker token for a switched-on TOURNAMENT account (docs/tournament-mode.md): its worker reads its
    config and reports its status with it. No session is ever handed out for it (the session route refuses every
    tournament account), so the worker can only run its dry run. Audited without the token."""
    account = db.get(PoAccount, account_id, with_for_update=True)
    if account is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    if account.kind != "tournament":
        raise AuthError(403, "not_tournament", "This is not a tournament account.")
    if not account.enabled:
        raise AuthError(409, "disabled", "This account is switched off.")
    token = tokens.issue_worker(db, account)
    audit(db, "worker_token_issued", None, None, account=account.id, kind=account.kind, account_user=account.user_id)
    db.commit()
    return Response(json.dumps({"token": token}), media_type="application/json", headers=NO_STORE)


class RealEventIn(BaseModel):
    """One finished real ladder from the real-money worker (po_demo/real.py RealBot._end). Unknown keys are ignored;
    the numbers are only shown in the alert text."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["ladder_result"]
    key: str = Field(min_length=1, max_length=120, pattern=r"^[a-z_]+:[A-Za-z0-9_.:-]{1,100}$")
    opt_in_id: int | None = Field(None, ge=0)
    ladder_id: int | None = None
    asset: str | None = Field(None, max_length=64)
    direction: str | None = Field(None, max_length=8)
    channel: str | None = Field(None, max_length=200)
    status: str | None = Field(None, max_length=32)
    final_level: int | None = None
    orders: int | None = None
    note: str | None = Field(None, max_length=300)
    pnl: float | None = None
    staked: float | None = None
    today_pnl: float | None = None


class RealEventOut(BaseModel):
    ok: bool
    alerts: int


@router.post("/accounts/{account_id}/real-events", response_model=RealEventOut)
def real_event(account_id: int, body: RealEventIn, request: Request, account: BotAccount, db: DB) -> RealEventOut:
    """Alerts for one finished real ladder (level, total staked, P&L, today's P&L) to the account's user and every
    owner, sent to Telegram by the backend's alerts round. A repeated key adds nothing. Only REAL accounts."""
    if account.kind != "real":
        raise AuthError(403, "not_real", "Real-money events are for REAL accounts only.")
    title, text = real.result_text(body.model_dump())
    made = real.alert(db, account, body.key, title, text,
                      f"{request.app.state.settings.dashboard_url.rstrip('/')}/live", clock.now())
    db.commit()
    return RealEventOut(ok=True, alerts=len(made))
