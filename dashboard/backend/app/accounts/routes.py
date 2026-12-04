"""/api/po-accounts: Pocket Option accounts per user (Epic 3).

The session frame goes in once (create or replace), is stored encrypted with its own SecretBox key and never leaves
the backend again; responses carry metadata and an 8-character fingerprint only. Every query is scoped with
`owned()`, so a user only ever sees or changes their own accounts; the owner sees all of them.
"""
import asyncio
from datetime import timedelta

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..auth.core import AuthError, Client, audit
from ..auth.deps import DB, Auth, ClientInfo, StepUpAuth, UserAuth, check_recent_2fa, owned
from ..auth.schemas import OkOut
from ..botapi.inuse import session_in_use
from ..models import PoAccount, User
from . import frames
from .check import run_check
from .schemas import AccountCreateIn, AccountOut, AccountPatchIn, AccountsMetaOut, EnableIn, LastTest, SessionIn

router = APIRouter(prefix="/api/po-accounts", tags=["po-accounts"])


def _out(a: PoAccount, email: str) -> AccountOut:
    last = None
    if a.last_test_at is not None:
        last = LastTest(at=a.last_test_at, ok=a.last_test_ok, balance=a.last_test_balance,
                        is_demo=a.last_test_is_demo, error=a.last_test_error)
    return AccountOut(id=a.id, user_id=a.user_id, user_email=email, label=a.label, kind=a.kind, enabled=a.enabled,
                      has_session=a.session_enc is not None,
                      session_fingerprint=a.session_fingerprint[:frames.FINGERPRINT_SHOWN]
                      if a.session_fingerprint else None,
                      session_updated_at=a.session_updated_at, endpoints=list(a.endpoints.get("urls", [])),
                      created_at=a.created_at, last_test=last)


def _load(db: Session, account_id: int, user: User, lock: bool = False) -> tuple[PoAccount, str]:
    """The account with its owner's email, or 404 (also for another user's account, so ids reveal nothing)."""
    q = owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id)
              .where(PoAccount.id == account_id), PoAccount, user)
    row = db.execute(q.with_for_update(of=PoAccount) if lock else q).first()
    if row is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    return row[0], row[1]


def _frame(raw: str, kind: str) -> str:
    try:
        return frames.validate_frame(raw, kind)
    except frames.BadFrame as e:
        raise AuthError(400, "invalid_frame", str(e)) from None


def _endpoints(request: Request, urls: list[str]) -> list[str]:
    try:
        return frames.validate_endpoints(urls, request.app.state.settings.po_domains)
    except frames.BadEndpoint as e:
        raise AuthError(400, "invalid_endpoint", str(e)) from None


def _store_session(request: Request, a: PoAccount, frame: str) -> None:
    a.session_enc = request.app.state.po_box.encrypt(frame)
    a.session_fingerprint = frames.fingerprint(frame)
    a.session_updated_at = clock.now()
    a.last_test_at = a.last_test_ok = a.last_test_balance = a.last_test_is_demo = a.last_test_error = None


def _audit(db: Session, action: str, client: Client, auth: Auth, a: PoAccount, **extra) -> None:
    audit(db, action, client, auth.user.id, account=a.id, kind=a.kind, account_user=a.user_id, **extra)


@router.get("/meta", response_model=AccountsMetaOut)
def meta(request: Request, auth: UserAuth) -> AccountsMetaOut:
    s = request.app.state.settings
    return AccountsMetaOut(default_endpoints={k: list(v) for k, v in frames.DEFAULT_ENDPOINTS.items()},
                           allowed_domains=list(s.po_domains), bot_session_guard=bool(s.po_demo_ssid_path),
                           test_timeout_s=s.po_test_timeout_s, test_min_interval_s=s.po_test_min_interval_s)


@router.get("", response_model=list[AccountOut])
def list_accounts(auth: UserAuth, db: DB) -> list[AccountOut]:
    q = owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id), PoAccount, auth.user)
    return [_out(a, email) for a, email in db.execute(q.order_by(User.email, PoAccount.id))]


@router.post("", response_model=AccountOut, status_code=201)
def create_account(body: AccountCreateIn, request: Request, auth: StepUpAuth, db: DB,
                   client: ClientInfo) -> AccountOut:
    """Adds an account with its session (step-up). Accounts start disabled; REAL ones can only be switched on
    with a second step-up and the label typed again."""
    owner = auth.user
    if body.user_id is not None and body.user_id != auth.user.id:
        if auth.user.role != "owner":
            raise AuthError(403, "forbidden", "Only the owner can add accounts for other users.")
        owner = db.get(User, body.user_id)
        if owner is None:
            raise AuthError(404, "not_found", "No such user.")
    frame = _frame(body.session_frame, body.kind)
    urls = _endpoints(request, list(frames.DEFAULT_ENDPOINTS[body.kind]) if body.endpoints is None else body.endpoints)
    a = PoAccount(user_id=owner.id, label=body.label, kind=body.kind, enabled=False, endpoints={"urls": urls},
                  created_at=clock.now())
    _store_session(request, a, frame)
    db.add(a)
    db.flush()
    _audit(db, "po_account_created", client, auth, a, label=a.label)
    db.commit()
    return _out(a, owner.email)


@router.patch("/{account_id}", response_model=AccountOut)
def update_account(account_id: int, body: AccountPatchIn, request: Request, auth: UserAuth, db: DB,
                   client: ClientInfo) -> AccountOut:
    """Rename (no 2FA) or change the socket URLs (step-up: they decide where the session is sent)."""
    a, email = _load(db, account_id, auth.user, lock=True)
    changed = []
    if body.endpoints is not None:
        check_recent_2fa(auth)
        urls = _endpoints(request, body.endpoints)
        if urls != a.endpoints.get("urls", []):
            a.endpoints = {"urls": urls}
            changed.append("endpoints")
    if body.label is not None and body.label != a.label:
        a.label = body.label
        changed.append("label")
    if changed:
        _audit(db, "po_account_updated", client, auth, a, fields=changed)
        db.commit()
    return _out(a, email)


@router.put("/{account_id}/session", response_model=AccountOut)
def replace_session(account_id: int, body: SessionIn, request: Request, auth: StepUpAuth, db: DB,
                    client: ClientInfo) -> AccountOut:
    """New session frame for an existing account (step-up). The old one is overwritten; the last test is cleared."""
    a, email = _load(db, account_id, auth.user, lock=True)
    _store_session(request, a, _frame(body.session_frame, a.kind))
    _audit(db, "po_account_session_replaced", client, auth, a)
    db.commit()
    return _out(a, email)


@router.post("/{account_id}/enable", response_model=AccountOut)
def enable_account(account_id: int, body: EnableIn, auth: UserAuth, db: DB, client: ClientInfo) -> AccountOut:
    """DEMO: plain switch. REAL: step-up AND the label typed again in `confirm`. Nothing reaches the bot yet."""
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.session_enc is None:
        raise AuthError(409, "no_session", "Add a session to this account first.")
    if a.kind == "real":
        check_recent_2fa(auth)
        if (body.confirm or "").strip() != a.label:
            raise AuthError(400, "confirmation_mismatch", "Type the account name exactly to switch on a REAL account.")
    if not a.enabled:
        a.enabled = True
        _audit(db, "po_account_enabled", client, auth, a)
        db.commit()
    return _out(a, email)


@router.post("/{account_id}/disable", response_model=AccountOut)
def disable_account(account_id: int, auth: UserAuth, db: DB, client: ClientInfo) -> AccountOut:
    """Switching off never needs 2FA."""
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.enabled:
        a.enabled = False
        _audit(db, "po_account_disabled", client, auth, a)
        db.commit()
    return _out(a, email)


@router.delete("/{account_id}", response_model=OkOut)
def delete_account(account_id: int, auth: StepUpAuth, db: DB, client: ClientInfo) -> OkOut:
    """Deletes the account and its encrypted session (step-up). The audit log keeps who, when, label and kind."""
    a, _ = _load(db, account_id, auth.user, lock=True)
    _audit(db, "po_account_deleted", client, auth, a, label=a.label)
    db.delete(a)
    db.commit()
    return OkOut()


def _refuse_bot_session(request: Request, a: PoAccount) -> None:
    """Pocket Option allows one socket per session, so testing the live demo bot's session would kick it off.
    With PO_DEMO_SSID_PATH set, a matching session is refused; an unreadable file refuses every test (fail closed)."""
    path = request.app.state.settings.po_demo_ssid_path
    if not path:
        return
    try:
        bot = frames.file_fingerprint(path)
    except (OSError, frames.BadFrame):
        raise AuthError(409, "bot_session_unknown",
                        "Cannot read the demo bot's session to compare, so no test runs. Check PO_DEMO_SSID_PATH.") \
            from None
    if bot == a.session_fingerprint:
        raise AuthError(409, "bot_session", "This is the session the demo bot is using. Testing it would disconnect "
                                            "the bot, so the test is refused.")


def _refuse_session_in_use(db: Session, a: PoAccount) -> None:
    """Epic 8 phase B: refuse the test while any account's bot reports being connected on this session, since a
    second login would knock that bot off (one socket per session)."""
    if session_in_use(db, a.session_fingerprint) is not None:
        raise AuthError(409, "bot_session", "A bot is connected on this session right now. Testing it would "
                                            "disconnect the bot, so the test is refused.")


@router.post("/{account_id}/test", response_model=AccountOut)
def test_connection(account_id: int, request: Request, auth: UserAuth, db: DB, client: ClientInfo) -> AccountOut:
    """Connect-only check (DEMO accounts): log in, prove demo, read the balance, disconnect. Never sends an order.
    At most once per PO_TEST_MIN_INTERVAL_S per account; the attempt counts even when it fails."""
    settings = request.app.state.settings
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.kind != "demo":
        raise AuthError(409, "not_supported", "Connection tests run on DEMO accounts only for now; the real Pocket "
                                              "Option endpoints are not confirmed yet.")
    if a.session_enc is None:
        raise AuthError(409, "no_session", "Add a session to this account first.")
    now = clock.now()
    wait = timedelta(seconds=settings.po_test_min_interval_s)
    if a.last_test_at is not None and now - a.last_test_at < wait:
        left = int((a.last_test_at + wait - now).total_seconds()) + 1
        raise AuthError(429, "rate_limited", f"One test per minute per account. Try again in {left} s.")
    _refuse_bot_session(request, a)
    _refuse_session_in_use(db, a)
    urls = list(a.endpoints.get("urls", []))
    if not urls:
        raise AuthError(409, "no_endpoints", "Add at least one socket URL first.")
    a.last_test_at = now
    db.commit()   # claims the slot before the slow part, so a second click waits a minute

    result = asyncio.run(run_check(request.app.state.po_box.decrypt(a.session_enc), urls, settings.po_test_timeout_s,
                                   connect=request.app.state.po_connect))
    a, email = _load(db, account_id, auth.user, lock=True)
    a.last_test_ok, a.last_test_balance = result.ok, result.balance
    a.last_test_is_demo, a.last_test_error = result.is_demo, result.error
    _audit(db, "po_account_tested", client, auth, a, ok=result.ok, is_demo=result.is_demo)
    db.commit()
    return _out(a, email)
