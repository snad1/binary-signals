"""/internal/bot: the demo bot pulls its config and pushes its status (Epic 8 phase A).

Only the internal app (app/botapi/app.py, loopback port) mounts this router. Every call carries
`Authorization: Bearer <bot token>`; the token is looked up by its SHA-256 and must belong to the account in the
path (another account answers 403 `wrong_account`). No cookies, no browser: CSRF does not apply.
"""
import json
import math
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import update

from .. import clock
from ..auth.core import AuthError
from ..auth.deps import DB
from ..models import BotControl, BotStatus, BotToken, PoAccount
from . import tokens
from .payload import build_config

router = APIRouter(prefix="/internal/bot", tags=["bot"])


def bot_auth(request: Request, account_id: int, db: DB) -> PoAccount:
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(401, "bot_token_missing", "A bot token is required.")
    row: BotToken | None = tokens.find(db, token.strip())
    if row is None:
        raise AuthError(401, "bot_token_invalid", "This bot token is not valid.")
    if row.account_id != account_id:
        raise AuthError(403, "wrong_account", "This bot token belongs to another account.")
    account = db.get(PoAccount, account_id)
    if account is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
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
    state: Literal["running", "paused", "stopping", "stopped", "disabled", "halted"]
    source: Literal["dashboard", "cache", "file"]
    halted: bool = False
    halt_reason: str | None = Field(None, max_length=300)
    running: int | None = Field(None, ge=0)
    scheduled: int | None = Field(None, ge=0)
    note: str | None = Field(None, max_length=300)
    bot_version: str | None = Field(None, max_length=32)

    @field_validator("heartbeat_utc", "balance")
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
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    row.received_at, row.mismatch_since = now, mismatch_since
    if body.applied_control_version:
        db.execute(update(BotControl).where(BotControl.account_id == account.id,
                                            BotControl.version == body.applied_control_version,
                                            BotControl.applied_at.is_(None)).values(applied_at=now))
    db.commit()
    return StatusOut(ok=True, latest_version=latest, received_at=now)
