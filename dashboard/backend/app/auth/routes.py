"""/api/auth/* (login, 2FA, enrolment, sessions, step-up) and /api/invites/* (accept an invite)."""
import uuid

from fastapi import APIRouter, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import clock
from ..models import AuthSession, Invite, RecoveryCode, User
from . import policy
from .core import (
    AuthError,
    Client,
    audit,
    bad_code,
    bad_credentials,
    clear_failures,
    end_sessions,
    find_session,
    is_dead,
    is_locked,
    promote,
    purge_expired,
    record_failure,
    start_session,
    too_many,
)
from .deps import (
    DB,
    ClientInfo,
    CurrentAuth,
    StepUpAuth,
    UserAuth,
    clear_session_cookie,
    cookie_name,
    set_session_cookie,
)
from .schemas import (
    AcceptInviteIn,
    CodeIn,
    EnrolStartOut,
    InvitePreviewOut,
    LoginIn,
    MeOut,
    OkOut,
    RecoveryCodesOut,
    SessionOut,
    StageOut,
    StepUpOut,
)
from .security import (
    email_key,
    hash_password,
    hash_recovery_code,
    match_totp,
    new_recovery_code,
    new_totp_secret,
    qr_svg_data_url,
    sha256_hex,
    totp_uri,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
invites = APIRouter(prefix="/api/invites", tags=["invites"])


def _box(request: Request):
    return request.app.state.totp_box


def _check_totp(request: Request, user: User, code: str | None) -> bool:
    """Accepts a current, unused TOTP code and marks its time step used."""
    if not code or user.totp_secret_enc is None:
        return False
    step = match_totp(_box(request).decrypt(user.totp_secret_enc), code, clock.now(), user.totp_last_step)
    if step is None:
        return False
    user.totp_last_step = step
    return True


def _use_recovery_code(db: Session, user: User, code: str) -> int | None:
    """Marks a matching unused recovery code used; returns how many are left, or None when it did not match."""
    rc = db.scalar(select(RecoveryCode).where(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None),
                                              RecoveryCode.code_hash == hash_recovery_code(code)).with_for_update())
    if rc is None:
        return None
    rc.used_at = clock.now()
    db.flush()
    return db.scalar(select(func.count()).select_from(RecoveryCode)
                     .where(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)))


def _new_recovery_codes(db: Session, user: User) -> list[str]:
    db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    codes = [new_recovery_code() for _ in range(policy.RECOVERY_CODE_COUNT)]
    db.add_all(RecoveryCode(user_id=user.id, code_hash=hash_recovery_code(c), created_at=clock.now()) for c in codes)
    return codes


def _guard_attempts(db: Session, user: User, client: Client) -> str:
    key = email_key(user.email)
    if is_locked(db, key, client.ip):
        raise too_many()
    return key


def _fail_code(db: Session, key: str, user: User, client: Client, action: str) -> AuthError:
    record_failure(db, key, client)
    audit(db, action, client, user.id, reason="bad_code")
    db.commit()
    return bad_code()


@router.post("/login", response_model=StageOut)
def login(body: LoginIn, request: Request, response: Response, db: DB,
          client: ClientInfo) -> StageOut:
    """Step 1: email + password. Same message and the same argon2 cost whether the email exists or not."""
    email = body.email.strip().lower()
    key = email_key(email)
    user = db.scalar(select(User).where(User.email == email))
    if is_locked(db, key, client.ip):
        audit(db, "login_locked", client, user.id if user else None)
        db.commit()
        raise too_many()
    ok = verify_password(user.password_hash if user else None, body.password)
    if not ok or user is None or user.disabled_at is not None:
        record_failure(db, key, client)
        reason = "unknown_email" if user is None else ("disabled" if ok else "bad_password")
        audit(db, "login_failure", client, user.id if user else None, reason=reason)
        db.commit()
        raise bad_credentials()
    old = request.cookies.get(cookie_name(request))
    if old and (prev := find_session(db, old)) is not None:
        db.delete(prev)
    purge_expired(db)
    stage = "mfa" if user.totp_confirmed_at is not None else "enrol"
    s, token = start_session(db, user, stage, client)
    db.commit()
    set_session_cookie(request, response, token, s)
    return StageOut(stage=stage)


@router.post("/2fa", response_model=StageOut)
def second_factor(body: CodeIn, request: Request, response: Response, auth: CurrentAuth,
                  db: DB, client: ClientInfo) -> StageOut:
    """Step 2: a TOTP code or one recovery code turns a pending session into a full one."""
    if auth.session.stage != "mfa":
        raise AuthError(400, "wrong_stage", "This sign-in step is already done.")
    user = auth.user
    key = _guard_attempts(db, user, client)
    method = "totp"
    if body.recovery_code:
        left = _use_recovery_code(db, user, body.recovery_code)
        if left is None:
            raise _fail_code(db, key, user, client, "login_failure")
        method = "recovery_code"
        audit(db, "recovery_code_used", client, user.id, remaining=left)
    elif not _check_totp(request, user, body.code):
        raise _fail_code(db, key, user, client, "login_failure")
    token = promote(db, auth.session)
    clear_failures(db, key)
    audit(db, "login_success", client, user.id, method=method)
    db.commit()
    set_session_cookie(request, response, token, auth.session)
    return StageOut(stage="full")


@router.post("/enrol/start", response_model=EnrolStartOut)
def enrol_start(request: Request, auth: CurrentAuth,
                db: DB) -> EnrolStartOut:
    """New authenticator secret for a user who has none yet. The secret is returned here once and stored encrypted;
    calling again replaces it (e.g. the QR code was closed before scanning)."""
    if auth.session.stage != "enrol":
        raise AuthError(400, "wrong_stage", "Two-factor authentication is already set up.")
    secret = new_totp_secret()
    auth.user.totp_secret_enc = _box(request).encrypt(secret)
    auth.user.totp_last_step = None
    db.commit()
    uri = totp_uri(secret, auth.user.email)
    return EnrolStartOut(secret=secret, otpauth_uri=uri, qr_svg=qr_svg_data_url(uri))


@router.post("/enrol/confirm", response_model=RecoveryCodesOut)
def enrol_confirm(body: CodeIn, request: Request, response: Response, auth: CurrentAuth,
                  db: DB, client: ClientInfo) -> RecoveryCodesOut:
    """First valid code proves the app is set up: 2FA on, 10 recovery codes (shown once), session becomes full."""
    if auth.session.stage != "enrol" or auth.user.totp_secret_enc is None:
        raise AuthError(400, "wrong_stage", "Start the set-up first.")
    user = auth.user
    key = _guard_attempts(db, user, client)
    if not _check_totp(request, user, body.code):
        raise _fail_code(db, key, user, client, "2fa_enrol_failure")
    user.totp_confirmed_at = clock.now()
    codes = _new_recovery_codes(db, user)
    token = promote(db, auth.session)
    clear_failures(db, key)
    audit(db, "2fa_enrolled", client, user.id)
    audit(db, "login_success", client, user.id, method="enrolment")
    db.commit()
    set_session_cookie(request, response, token, auth.session)
    return RecoveryCodesOut(recovery_codes=codes)


@router.get("/me", response_model=MeOut)
def me(auth: CurrentAuth, db: DB) -> MeOut:
    left = None
    if auth.session.stage == "full":
        left = db.scalar(select(func.count()).select_from(RecoveryCode)
                         .where(RecoveryCode.user_id == auth.user.id, RecoveryCode.used_at.is_(None)))
    return MeOut(id=auth.user.id, email=auth.user.email, role=auth.user.role, stage=auth.session.stage,
                 last_2fa_at=auth.session.last_2fa_at, recovery_codes_left=left)


@router.post("/step-up", response_model=StepUpOut)
def step_up(body: CodeIn, request: Request, auth: UserAuth, db: DB,
            client: ClientInfo) -> StepUpOut:
    """Fresh TOTP code for this session; sensitive actions accept it for STEP_UP_MAX_AGE."""
    key = _guard_attempts(db, auth.user, client)
    if not _check_totp(request, auth.user, body.code):
        raise _fail_code(db, key, auth.user, client, "step_up_failure")
    auth.session.last_2fa_at = clock.now()
    audit(db, "step_up", client, auth.user.id)
    db.commit()
    return StepUpOut(last_2fa_at=auth.session.last_2fa_at)


@router.post("/logout", response_model=OkOut)
def logout(request: Request, response: Response, auth: CurrentAuth,
           db: DB, client: ClientInfo) -> OkOut:
    db.delete(auth.session)
    audit(db, "logout", client, auth.user.id)
    db.commit()
    clear_session_cookie(request, response)
    return OkOut()


@router.post("/logout-all", response_model=OkOut)
def logout_all(request: Request, response: Response, auth: UserAuth,
               db: DB, client: ClientInfo) -> OkOut:
    """Ends every session of this user, this one included."""
    n = end_sessions(db, auth.user.id)
    audit(db, "logout_all", client, auth.user.id, sessions=n)
    db.commit()
    clear_session_cookie(request, response)
    return OkOut()


@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(auth: UserAuth, db: DB) -> list[SessionOut]:
    now = clock.now()
    rows = db.scalars(select(AuthSession).where(AuthSession.user_id == auth.user.id)
                      .order_by(AuthSession.last_seen_at.desc())).all()
    return [SessionOut(id=s.id, created_at=s.created_at, last_seen_at=s.last_seen_at, expires_at=s.expires_at,
                       absolute_expires_at=s.absolute_expires_at, ip=s.ip, user_agent=s.user_agent,
                       current=s.id == auth.session.id)
            for s in rows if s.stage == "full" and not is_dead(s, now)]


@router.delete("/sessions/{session_id}", response_model=OkOut)
def revoke_session(session_id: uuid.UUID, request: Request, response: Response, auth: UserAuth,
                   db: DB, client: ClientInfo) -> OkOut:
    if end_sessions(db, auth.user.id, only=session_id) == 0:
        raise AuthError(404, "not_found", "That session does not exist.")
    audit(db, "session_revoked", client, auth.user.id, session=str(session_id))
    db.commit()
    if session_id == auth.session.id:
        clear_session_cookie(request, response)
    return OkOut()


@router.post("/recovery-codes", response_model=RecoveryCodesOut)
def regenerate_recovery_codes(auth: StepUpAuth, db: DB,
                              client: ClientInfo) -> RecoveryCodesOut:
    """10 new codes; the old ones stop working. Needs a recent 2FA (step-up)."""
    codes = _new_recovery_codes(db, auth.user)
    audit(db, "recovery_codes_regenerated", client, auth.user.id)
    db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


def _open_invite(db: Session, token: str, lock: bool = False) -> Invite:
    q = select(Invite).where(Invite.token_hash == sha256_hex(token))
    inv = db.scalar(q.with_for_update() if lock else q)
    if inv is None or inv.used_at is not None or inv.revoked_at is not None or clock.now() >= inv.expires_at:
        raise AuthError(404, "invite_invalid", "This invite link is not valid any more. Ask for a new one.")
    return inv


@invites.get("/{token}", response_model=InvitePreviewOut)
def preview_invite(token: str, db: DB) -> InvitePreviewOut:
    inv = _open_invite(db, token)
    return InvitePreviewOut(email=inv.email, expires_at=inv.expires_at)


@invites.post("/accept", response_model=StageOut)
def accept_invite(body: AcceptInviteIn, request: Request, response: Response, db: DB,
                  client: ClientInfo) -> StageOut:
    """Creates the account and a session that can only enrol 2FA. The invite row is locked, so it works once."""
    inv = _open_invite(db, body.token, lock=True)
    if db.scalar(select(User.id).where(User.email == inv.email)) is not None:
        raise AuthError(409, "invite_invalid", "This invite link is not valid any more. Ask for a new one.")
    user = User(email=inv.email, password_hash=hash_password(body.password), role=inv.role, created_at=clock.now())
    db.add(user)
    db.flush()
    inv.used_at, inv.used_by = clock.now(), user.id
    audit(db, "invite_used", client, user.id, invite=inv.id)
    s, token = start_session(db, user, "enrol", client)
    db.commit()
    set_session_cookie(request, response, token, s)
    return StageOut(stage="enrol")
