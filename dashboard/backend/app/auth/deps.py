"""FastAPI dependencies: database session, client info, the logged-in user, roles, step-up 2FA and CSRF."""
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Select
from sqlalchemy.orm import Session, sessionmaker

from .. import clock
from ..models import AuthSession, User
from . import policy
from .core import AuthError, Client, find_session, is_dead, not_authenticated, touch


def cookie_name(request: Request) -> str:
    return policy.COOKIE_NAME_SECURE if request.app.state.settings.cookie_secure else policy.COOKIE_NAME_DEV


def set_session_cookie(request: Request, response: Response, token: str, s: AuthSession) -> None:
    max_age = max(0, int((s.expires_at - clock.now()).total_seconds()))
    response.set_cookie(cookie_name(request), token, max_age=max_age, path="/", httponly=True,
                        secure=request.app.state.settings.cookie_secure, samesite="lax")


def clear_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(cookie_name(request), path="/", httponly=True,
                           secure=request.app.state.settings.cookie_secure, samesite="lax")


def _maybe_db(request: Request) -> Iterator[Session | None]:
    maker: sessionmaker | None = request.app.state.sessionmaker
    if maker is None:
        yield None
        return
    with maker() as db:
        yield db


MaybeDB = Annotated[Session | None, Depends(_maybe_db)]


def get_db(db: MaybeDB) -> Session:
    if db is None:
        raise AuthError(503, "not_configured", "Sign-in is not available: the dashboard database is not set up.")
    return db


def client_info(request: Request) -> Client:
    ip = request.client.host if request.client else "unknown"
    if request.app.state.settings.trust_forwarded_for:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            ip = fwd.split(",")[-1].strip() or ip
    return Client(ip=ip[:64], user_agent=(request.headers.get("user-agent") or "")[:400])


@dataclass
class Auth:
    session: AuthSession
    user: User
    token: str


def current_session(request: Request, response: Response, maybe_db: MaybeDB) -> Auth:
    """Any live session, pending or full. Expired rows are deleted; a full session slides its idle expiry."""
    token = request.cookies.get(cookie_name(request))
    if not token:
        raise not_authenticated()
    db = get_db(maybe_db)
    s = find_session(db, token)
    if s is None:
        raise not_authenticated()
    now = clock.now()
    user = db.get(User, s.user_id)
    if is_dead(s, now) or user is None or user.disabled_at is not None:
        db.delete(s)
        db.commit()
        raise AuthError(401, "session_expired", "Your session has ended. Please sign in again.")
    if touch(s, now):
        db.commit()
        set_session_cookie(request, response, token, s)
    return Auth(session=s, user=user, token=token)


CurrentAuth = Annotated[Auth, Depends(current_session)]


def require_user(auth: CurrentAuth) -> Auth:
    """A fully signed-in user (password and 2FA done)."""
    if auth.session.stage == "mfa":
        raise AuthError(401, "mfa_required", "Enter the code from your authenticator app.")
    if auth.session.stage == "enrol":
        raise AuthError(401, "enrol_required", "Set up two-factor authentication to continue.")
    return auth


UserAuth = Annotated[Auth, Depends(require_user)]


def require_owner(auth: UserAuth) -> Auth:
    if auth.user.role != "owner":
        raise AuthError(403, "forbidden", "Only the owner can do this.")
    return auth


def check_recent_2fa(auth: Auth, max_age: timedelta = policy.STEP_UP_MAX_AGE) -> None:
    """403 `step_up_required` unless this session passed 2FA within `max_age`. For handlers where only some
    requests are sensitive (e.g. switching on a REAL account but not a demo one)."""
    last = auth.session.last_2fa_at
    if last is None or clock.now() - last > max_age:
        raise AuthError(403, "step_up_required", "Confirm with a code from your authenticator app.")


def require_recent_2fa(max_age: timedelta = policy.STEP_UP_MAX_AGE) -> Callable[..., Auth]:
    """Dependency factory for sensitive actions: 403 `step_up_required` unless this session passed 2FA within
    `max_age`. The frontend then asks for a code, posts it to /api/auth/step-up and retries."""

    def dep(auth: UserAuth) -> Auth:
        check_recent_2fa(auth, max_age)
        return auth

    return dep


DB = Annotated[Session, Depends(get_db)]
ClientInfo = Annotated[Client, Depends(client_info)]
OwnerAuth = Annotated[Auth, Depends(require_owner)]
StepUpAuth = Annotated[Auth, Depends(require_recent_2fa())]


def owned[T](stmt: Select[tuple[T]], model: type, user: User) -> Select[tuple[T]]:
    """Limit a query on a table with `user_id` to the caller's rows; the owner sees everything."""
    if user.role == "owner":
        return stmt
    return stmt.where(model.user_id == user.id)


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def csrf_guard(request: Request, call_next):
    """State-changing /api calls must carry `X-Requested-With: bsdash`. A cross-site form or image cannot set a
    custom header, and a cross-site fetch that sets one needs a CORS preflight, which this API never allows."""
    if (request.method not in SAFE_METHODS and request.url.path.startswith("/api/")
            and request.headers.get(policy.CSRF_HEADER) != policy.CSRF_VALUE):
        return JSONResponse({"detail": "Request blocked: missing the dashboard's request header.", "code": "csrf"},
                            status_code=403)
    return await call_next(request)


def auth_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AuthError)
    resp = JSONResponse({"detail": exc.message, "code": exc.code}, status_code=exc.status)
    if exc.code in ("not_authenticated", "session_expired") and request.cookies.get(cookie_name(request)):
        clear_session_cookie(request, resp)
    return resp


def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """FastAPI's 422, minus the `input` and `ctx` it echoes: a bad request body may hold a PO session frame or a
    password, and neither goes back out."""
    assert isinstance(exc, RequestValidationError)
    errors = [{k: v for k, v in e.items() if k not in ("input", "ctx", "url")} for e in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)
