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
from ..auth.core import AuthError, audit
from ..auth.deps import DB
from ..models import BotControl, BotStatus, BotToken, LadderControl, PoAccount, SupervisorToken, WorkerToken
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
    mode: Literal["dry", "live"] | None = None
    tournament_guard: str | None = Field(None, max_length=300)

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
    REAL account, a switched-off one, one without a session, and while another account's bot is connected on the
    same session (one socket per session). Never cached (no-store), never logged; every hand-out is audited
    (without the frame)."""
    box = request.app.state.po_box
    if box is None:
        raise AuthError(503, "session_unavailable", "The bot API cannot decrypt sessions: DASHBOARD_SECRET_KEY is "
                                                    "not set for it.")
    if account.kind != "demo":
        raise AuthError(403, "real_refused", "This is a REAL account: the demo bot never gets its session.")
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


class SupervisorAccounts(BaseModel):
    accounts: list[SupervisorAccount]


@router.get("/supervisor/accounts", response_model=SupervisorAccounts)
def supervisor_accounts(_: Supervisor, db: DB) -> SupervisorAccounts:
    """Every PO account with what the supervisor needs to decide which to run: kind, switch, whether it has a
    session and its fingerprint (a SHA-256, never the session)."""
    rows = db.scalars(select(PoAccount).order_by(PoAccount.id))
    return SupervisorAccounts(accounts=[SupervisorAccount(
        id=a.id, kind=a.kind, enabled=a.enabled, has_session=a.session_enc is not None,
        session_fingerprint=a.session_fingerprint if a.session_enc is not None else None) for a in rows])


@router.post("/supervisor/accounts/{account_id}/worker-token")
def worker_token(account_id: int, _: Supervisor, db: DB) -> Response:
    """A fresh worker token for a switched-on DEMO account with a session (the previous one stops working).
    REAL accounts are refused. Audited without the token."""
    account = db.get(PoAccount, account_id, with_for_update=True)
    if account is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    if account.kind != "demo":
        raise AuthError(403, "real_refused", "This is a REAL account: the demo bot never runs it.")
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
    non-demo account), so the worker can only run its dry run. Audited without the token."""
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
