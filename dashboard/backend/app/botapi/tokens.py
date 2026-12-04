"""Bot API tokens, stored as SHA-256 only.

- Bot token (`bsb_`): one per DEMO account, created or rotated from the CLI by the owner on the server; the single
  po-demo bot uses it (Epic 8 phase A).
- Supervisor token (`bss_`): one in all, from the CLI (`supervisor-token`); it may only list the accounts and get
  worker tokens (Epic 8 phase B).
- Worker token (`bsw_`): one per account, handed to the supervisor for the worker it starts; the same rights as a
  bot token for that one account. A new one replaces the old, so a worker started earlier loses access.
- Recorder token (`bsr_`): one in all, from the CLI (`recorder-token`); it may only read the recorder's channel list
  (Epic 9).
"""
import secrets

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import clock
from ..auth.core import audit
from ..auth.security import sha256_hex
from ..models import BotToken, PoAccount, RecorderToken, SupervisorToken, WorkerToken

PREFIX = "bsb_"
SUPERVISOR_PREFIX = "bss_"
WORKER_PREFIX = "bsw_"
RECORDER_PREFIX = "bsr_"


class TokenError(Exception):
    pass


def new_bot_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def issue(db: Session, account_id: int) -> tuple[str, bool]:
    """Create the account's token, or replace it (the old one stops working at once). Returns (token, rotated).
    REAL accounts are refused: phase A runs the demo bot only. Commits."""
    account = db.get(PoAccount, account_id, with_for_update=True)
    if account is None:
        raise TokenError(f"No Pocket Option account with id {account_id}.")
    if account.kind != "demo":
        raise TokenError("Bot tokens are for DEMO accounts only: this bot never runs a REAL account.")
    token = new_bot_token()
    row = db.scalar(select(BotToken).where(BotToken.account_id == account_id))
    rotated = row is not None
    if row is None:
        db.add(BotToken(account_id=account_id, token_hash=sha256_hex(token), created_at=clock.now()))
    else:
        row.token_hash, row.created_at, row.last_used_at = sha256_hex(token), clock.now(), None
    audit(db, "bot_token_rotated" if rotated else "bot_token_created", None, None, account=account_id,
          kind=account.kind, account_user=account.user_id, via="cli")
    db.commit()
    return token, rotated


def revoke(db: Session, account_id: int) -> bool:
    """Delete the account's token. True when there was one. Commits."""
    n = db.execute(delete(BotToken).where(BotToken.account_id == account_id)).rowcount
    if n:
        audit(db, "bot_token_revoked", None, None, account=account_id, via="cli")
    db.commit()
    return bool(n)


def find(db: Session, token: str) -> BotToken | WorkerToken | None:
    """The bot or worker token row for `token`; both carry `account_id`."""
    h = sha256_hex(token)
    return (db.scalar(select(BotToken).where(BotToken.token_hash == h))
            or db.scalar(select(WorkerToken).where(WorkerToken.token_hash == h)))


def issue_supervisor(db: Session) -> tuple[str, bool]:
    """Create the supervisor token, replacing any earlier one. Returns (token, rotated). Commits."""
    token = SUPERVISOR_PREFIX + secrets.token_urlsafe(32)
    rotated = bool(db.execute(delete(SupervisorToken)).rowcount)
    db.add(SupervisorToken(token_hash=sha256_hex(token), created_at=clock.now()))
    audit(db, "supervisor_token_rotated" if rotated else "supervisor_token_created", None, None, via="cli")
    db.commit()
    return token, rotated


def revoke_supervisor(db: Session) -> bool:
    """Delete the supervisor token. True when there was one. Commits."""
    n = db.execute(delete(SupervisorToken)).rowcount
    if n:
        audit(db, "supervisor_token_revoked", None, None, via="cli")
    db.commit()
    return bool(n)


def find_supervisor(db: Session, token: str) -> SupervisorToken | None:
    return db.scalar(select(SupervisorToken).where(SupervisorToken.token_hash == sha256_hex(token)))


def issue_recorder(db: Session) -> tuple[str, bool]:
    """Create the recorder token, replacing any earlier one. Returns (token, rotated). Commits."""
    token = RECORDER_PREFIX + secrets.token_urlsafe(32)
    rotated = bool(db.execute(delete(RecorderToken)).rowcount)
    db.add(RecorderToken(token_hash=sha256_hex(token), created_at=clock.now()))
    audit(db, "recorder_token_rotated" if rotated else "recorder_token_created", None, None, via="cli")
    db.commit()
    return token, rotated


def revoke_recorder(db: Session) -> bool:
    """Delete the recorder token. True when there was one. Commits."""
    n = db.execute(delete(RecorderToken)).rowcount
    if n:
        audit(db, "recorder_token_revoked", None, None, via="cli")
    db.commit()
    return bool(n)


def find_recorder(db: Session, token: str) -> RecorderToken | None:
    return db.scalar(select(RecorderToken).where(RecorderToken.token_hash == sha256_hex(token)))


def issue_worker(db: Session, account: PoAccount) -> str:
    """A fresh worker token for `account` (callers check it is a switched-on DEMO account). Replaces the previous
    one. Does not commit."""
    token = WORKER_PREFIX + secrets.token_urlsafe(32)
    db.execute(delete(WorkerToken).where(WorkerToken.account_id == account.id))
    db.add(WorkerToken(account_id=account.id, token_hash=sha256_hex(token), created_at=clock.now()))
    return token
