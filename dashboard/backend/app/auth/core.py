"""Session lifecycle, lockout counters and audit records. Pure DB logic; HTTP lives in deps.py and routes."""
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import clock
from ..models import AuditLog, AuthSession, LoginFailure, User
from . import policy
from .security import new_token, sha256_hex


class AuthError(Exception):
    """An API error with a stable machine `code` for the frontend and a plain message for people."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def not_authenticated() -> AuthError:
    return AuthError(401, "not_authenticated", "Please sign in.")


def bad_credentials() -> AuthError:
    return AuthError(401, "invalid_credentials", "Email or password is wrong.")


def bad_code() -> AuthError:
    return AuthError(400, "invalid_code", "That code did not work. Try the next one from your app.")


def too_many() -> AuthError:
    return AuthError(429, "too_many_attempts", "Too many attempts. Wait 15 minutes and try again.")


@dataclass
class Client:
    ip: str
    user_agent: str


def audit(db: Session, action: str, client: Client | None, user_id: int | None = None, **detail) -> None:
    db.add(AuditLog(user_id=user_id, action=action, detail=detail, at=clock.now(),
                    ip=client.ip if client else None, user_agent=client.user_agent if client else None))


def record_failure(db: Session, email_key: str, client: Client) -> None:
    db.add(LoginFailure(email_hash=email_key, ip=client.ip, at=clock.now()))


def is_locked(db: Session, email_key: str, ip: str) -> bool:
    """True when this email or this IP had too many failures in the last LOCK_WINDOW."""
    since = clock.now() - policy.LOCK_WINDOW
    per_email = db.scalar(select(func.count()).select_from(LoginFailure)
                          .where(LoginFailure.email_hash == email_key, LoginFailure.at > since))
    if per_email >= policy.MAX_FAILURES_PER_ACCOUNT:
        return True
    per_ip = db.scalar(select(func.count()).select_from(LoginFailure)
                       .where(LoginFailure.ip == ip, LoginFailure.at > since))
    return per_ip >= policy.MAX_FAILURES_PER_IP


def clear_failures(db: Session, email_key: str) -> None:
    db.execute(delete(LoginFailure).where(LoginFailure.email_hash == email_key))


def purge_expired(db: Session) -> None:
    now = clock.now()
    db.execute(delete(AuthSession).where((AuthSession.expires_at <= now) | (AuthSession.absolute_expires_at <= now)))
    db.execute(delete(LoginFailure).where(LoginFailure.at <= now - policy.LOCK_WINDOW))


def start_session(db: Session, user: User, stage: str, client: Client) -> tuple[AuthSession, str]:
    """New session row; returns it with the cookie token (only its hash is stored)."""
    now = clock.now()
    token = new_token()
    if stage == "full":
        idle, absolute = now + policy.SESSION_IDLE, now + policy.SESSION_ABSOLUTE
    else:
        idle = absolute = now + policy.PENDING_TTL
    s = AuthSession(user_id=user.id, token_hash=sha256_hex(token), stage=stage, created_at=now, last_seen_at=now,
                    expires_at=idle, absolute_expires_at=absolute, ip=client.ip, user_agent=client.user_agent,
                    last_2fa_at=now if stage == "full" else None)
    db.add(s)
    db.flush()
    return s, token


def promote(db: Session, s: AuthSession) -> str:
    """Pending session passed its 2FA step: new token (no fixation), login time and the 90-day clock start now."""
    now = clock.now()
    token = new_token()
    s.token_hash = sha256_hex(token)
    s.stage = "full"
    s.created_at = s.last_seen_at = s.last_2fa_at = now
    s.absolute_expires_at = now + policy.SESSION_ABSOLUTE
    s.expires_at = now + policy.SESSION_IDLE
    db.flush()
    return token


def is_dead(s: AuthSession, now: datetime) -> bool:
    return now >= s.expires_at or now >= s.absolute_expires_at


def touch(s: AuthSession, now: datetime) -> bool:
    """Slide the idle expiry, never past the absolute one. Returns True when the row changed.

    Skipped when the last refresh is younger than SESSION_REFRESH_EVERY, so browsing does not write on every request.
    """
    if s.stage != "full" or now - s.last_seen_at < policy.SESSION_REFRESH_EVERY:
        return False
    s.last_seen_at = now
    s.expires_at = min(now + policy.SESSION_IDLE, s.absolute_expires_at)
    return True


def find_session(db: Session, token: str) -> AuthSession | None:
    return db.scalar(select(AuthSession).where(AuthSession.token_hash == sha256_hex(token)))


def end_sessions(db: Session, user_id: int, only: uuid.UUID | None = None) -> int:
    q = delete(AuthSession).where(AuthSession.user_id == user_id)
    if only is not None:
        q = q.where(AuthSession.id == only)
    return db.execute(q).rowcount
