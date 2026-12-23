"""/api/admin/*: owner-only user list, disable/enable, invites and the audit log."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import clock
from ..models import AuditLog, AuthSession, Invite, User
from . import policy
from .core import AuthError, audit, end_sessions
from .deps import DB, Auth, ClientInfo, OwnerAuth, StepUpAuth, require_owner
from .schemas import AuditOut, InviteCreatedOut, InviteIn, InviteOut, OkOut, UserOut
from .security import new_token, sha256_hex

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_owner)])


def _invite_status(inv: Invite) -> str:
    if inv.used_at is not None:
        return "used"
    if inv.revoked_at is not None:
        return "revoked"
    return "expired" if clock.now() >= inv.expires_at else "pending"


def _invite_out(inv: Invite) -> InviteOut:
    return InviteOut(id=inv.id, email=inv.email, role=inv.role, created_at=inv.created_at, expires_at=inv.expires_at,
                     used_at=inv.used_at, revoked_at=inv.revoked_at, status=_invite_status(inv))


@router.get("/users", response_model=list[UserOut])
def list_users(db: DB) -> list[UserOut]:
    now = clock.now()
    live = (select(AuthSession.user_id, func.count().label("n"))
            .where(AuthSession.stage == "full", AuthSession.expires_at > now, AuthSession.absolute_expires_at > now)
            .group_by(AuthSession.user_id).subquery())
    rows = db.execute(select(User, func.coalesce(live.c.n, 0)).outerjoin(live, live.c.user_id == User.id)
                      .order_by(User.id)).all()
    return [UserOut(id=u.id, email=u.email, role=u.role, created_at=u.created_at,
                    two_factor=u.totp_confirmed_at is not None, disabled=u.disabled_at is not None,
                    active_sessions=n) for u, n in rows]


def _target(db: Session, user_id: int, auth: Auth) -> User:
    u = db.get(User, user_id)
    if u is None:
        raise AuthError(404, "not_found", "No such user.")
    if u.id == auth.user.id:
        raise AuthError(400, "self", "You cannot change your own account here.")
    return u


@router.post("/users/{user_id}/disable", response_model=OkOut)
def disable_user(user_id: int, auth: StepUpAuth, db: DB,
                 client: ClientInfo) -> OkOut:
    """Blocks sign-in and ends every session of that user at once."""
    u = _target(db, user_id, auth)
    u.disabled_at = u.disabled_at or clock.now()
    n = end_sessions(db, u.id)
    audit(db, "user_disabled", client, auth.user.id, target=u.id, email=u.email, sessions_ended=n)
    db.commit()
    return OkOut()


@router.post("/users/{user_id}/enable", response_model=OkOut)
def enable_user(user_id: int, auth: StepUpAuth, db: DB,
                client: ClientInfo) -> OkOut:
    u = _target(db, user_id, auth)
    u.disabled_at = None
    audit(db, "user_enabled", client, auth.user.id, target=u.id, email=u.email)
    db.commit()
    return OkOut()


@router.get("/invites", response_model=list[InviteOut])
def list_invites(db: DB, limit: int = Query(200, ge=1, le=500),
                 before: int | None = Query(None, ge=1)) -> list[InviteOut]:
    """Newest first, `limit` at a time; page with `before=<smallest id seen>`."""
    q = select(Invite)
    if before is not None:
        q = q.where(Invite.id < before)
    return [_invite_out(i) for i in db.scalars(q.order_by(Invite.id.desc()).limit(limit))]


@router.post("/invites", response_model=InviteCreatedOut, status_code=201)
def create_invite(body: InviteIn, auth: StepUpAuth, db: DB,
                  client: ClientInfo) -> InviteCreatedOut:
    """Single-use link valid for INVITE_TTL. The token is in this response only; the database keeps its hash."""
    if db.scalar(select(User.id).where(User.email == body.email)) is not None:
        raise AuthError(409, "exists", "A user with this email already exists.")
    token = new_token()
    now = clock.now()
    inv = Invite(token_hash=sha256_hex(token), email=body.email, role="user", created_by=auth.user.id,
                 created_at=now, expires_at=now + policy.INVITE_TTL)
    db.add(inv)
    db.flush()
    audit(db, "invite_created", client, auth.user.id, invite=inv.id, email=inv.email)
    db.commit()
    return InviteCreatedOut(**_invite_out(inv).model_dump(), path=f"/invite/{token}")


@router.delete("/invites/{invite_id}", response_model=OkOut)
def revoke_invite(invite_id: int, auth: OwnerAuth, db: DB,
                  client: ClientInfo) -> OkOut:
    inv = db.get(Invite, invite_id)
    if inv is None:
        raise AuthError(404, "not_found", "No such invite.")
    if inv.used_at is None and inv.revoked_at is None:
        inv.revoked_at = clock.now()
        audit(db, "invite_revoked", client, auth.user.id, invite=inv.id, email=inv.email)
        db.commit()
    return OkOut()


@router.get("/audit", response_model=list[AuditOut])
def audit_log(db: DB, limit: int = Query(100, ge=1, le=500), before: int | None = Query(None, ge=1),
              action: str | None = Query(None, max_length=64)) -> list[AuditOut]:
    """Newest first; page with `before=<smallest id seen>`."""
    q = select(AuditLog, User.email).outerjoin(User, User.id == AuditLog.user_id)
    if before is not None:
        q = q.where(AuditLog.id < before)
    if action:
        q = q.where(AuditLog.action == action)
    rows = db.execute(q.order_by(AuditLog.id.desc()).limit(limit)).all()
    return [AuditOut(id=a.id, at=a.at, action=a.action, user_id=a.user_id, email=email, ip=a.ip,
                     user_agent=a.user_agent, detail=a.detail) for a, email in rows]
