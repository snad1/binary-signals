"""Bot tokens: one per PO account, stored as SHA-256 only, created or rotated from the CLI (owner on the server)."""
import secrets

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import clock
from ..auth.core import audit
from ..auth.security import sha256_hex
from ..models import BotToken, PoAccount

PREFIX = "bsb_"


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


def find(db: Session, token: str) -> BotToken | None:
    return db.scalar(select(BotToken).where(BotToken.token_hash == sha256_hex(token)))
