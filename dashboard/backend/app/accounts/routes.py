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

from po_demo import money_rules

from .. import clock
from ..alerts.engine import deliver_one
from ..auth.core import AuthError, Client, audit
from ..auth.deps import DB, Auth, ClientInfo, StepUpAuth, UserAuth, check_recent_2fa, owned
from ..auth.schemas import OkOut
from ..botapi.inuse import session_in_use
from ..models import PoAccount, RealTrading, TournamentSettings, User
from ..money import store as money_store
from . import frames, real
from . import tournament as tour
from .check import run_check
from .schemas import (
    AccountCreateIn,
    AccountOut,
    AccountPatchIn,
    AccountsMetaOut,
    EnableIn,
    LastTest,
    RealOnIn,
    RealOut,
    SessionIn,
    TournamentIn,
)

router = APIRouter(prefix="/api/po-accounts", tags=["po-accounts"])


def _out(a: PoAccount, email: str, db: Session | None = None) -> AccountOut:
    last = None
    if a.last_test_at is not None:
        last = LastTest(at=a.last_test_at, ok=a.last_test_ok, balance=a.last_test_balance,
                        is_demo=a.last_test_is_demo, error=a.last_test_error)
    t = tour.out(db.get(TournamentSettings, a.id)) if db is not None and a.kind == tour.KIND else None
    return AccountOut(id=a.id, user_id=a.user_id, user_email=email, label=a.label, kind=a.kind, enabled=a.enabled,
                      has_session=a.session_enc is not None,
                      session_fingerprint=a.session_fingerprint[:frames.FINGERPRINT_SHOWN]
                      if a.session_fingerprint else None,
                      session_updated_at=a.session_updated_at, endpoints=list(a.endpoints.get("urls", [])),
                      created_at=a.created_at, last_test=last, tournament=t,
                      real=_real_out(db, a) if db is not None else None)


def _real_out(db: Session, a: PoAccount) -> RealOut | None:
    if a.kind != real.KIND:
        return None
    r = real.row(db, a)
    return RealOut(enabled=real.is_on(db, a), opt_in_id=r.opt_in_id if r else 0,
                   opted_in_at=r.opted_in_at if r else None, off_at=r.off_at if r else None,
                   off_reason=r.off_reason if r else None)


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
                           test_timeout_s=s.po_test_timeout_s, test_min_interval_s=s.po_test_min_interval_s,
                           tournament_stake_hard_max=money_rules.TOURNAMENT_STAKE_HARD_MAX,
                           tournament_defaults={"start_balance": money_rules.TOURNAMENT_START_BALANCE,
                                                "max_stake": money_rules.TOURNAMENT_DEFAULT_MAX_STAKE})


@router.get("", response_model=list[AccountOut])
def list_accounts(auth: UserAuth, db: DB) -> list[AccountOut]:
    q = owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id), PoAccount, auth.user)
    return [_out(a, email, db) for a, email in db.execute(q.order_by(User.email, PoAccount.id))]


def _create_tournament(body: AccountCreateIn, auth: Auth, db: Session, client: Client) -> AccountOut:
    """Owner only, for the owner's own use; step-up (the route's) plus the name typed again; no session."""
    if auth.user.role != "owner":
        raise AuthError(403, "forbidden", "Only the owner can add a tournament account.")
    if body.user_id is not None and body.user_id != auth.user.id:
        raise AuthError(403, "forbidden", "A tournament account is the owner's own; it cannot be added for others.")
    if (body.confirm or "").strip() != body.label:
        raise AuthError(400, "confirmation_mismatch", "Type the account name exactly to add a tournament account.")
    if body.session_frame or body.endpoints:
        raise AuthError(400, "not_supported", "A tournament account takes no session or socket URL: it runs as a dry "
                                              "run that never connects to Pocket Option.")
    if body.tournament is None:
        raise AuthError(400, "invalid_tournament", "Give the tournament's name, start balance and max stake.")
    tour.check(body.tournament)
    a = PoAccount(user_id=auth.user.id, label=body.label, kind=tour.KIND, enabled=False, endpoints={"urls": []},
                  created_at=clock.now())
    db.add(a)
    db.flush()
    tour.create(db, a, body.tournament, auth.user.id)
    _audit(db, "po_account_created", client, auth, a, label=a.label, tournament=body.tournament.name,
           start_balance=body.tournament.start_balance, max_stake=body.tournament.max_stake)
    db.commit()
    return _out(a, auth.user.email, db)


@router.post("", response_model=AccountOut, status_code=201)
def create_account(body: AccountCreateIn, request: Request, auth: StepUpAuth, db: DB,
                   client: ClientInfo) -> AccountOut:
    """Adds an account with its session (step-up). Accounts start disabled; REAL ones can only be switched on
    with a second step-up and the label typed again. A TOURNAMENT account (owner only) is added with the label
    typed again and its tournament, and holds no session."""
    if body.kind == tour.KIND:
        return _create_tournament(body, auth, db, client)
    if body.session_frame is None:
        raise AuthError(400, "invalid_frame", "Paste the session frame.")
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
    return _out(a, owner.email, db)


@router.patch("/{account_id}", response_model=AccountOut)
def update_account(account_id: int, body: AccountPatchIn, request: Request, auth: UserAuth, db: DB,
                   client: ClientInfo) -> AccountOut:
    """Rename (no 2FA) or change the socket URLs (step-up: they decide where the session is sent)."""
    a, email = _load(db, account_id, auth.user, lock=True)
    changed = []
    if body.endpoints is not None:
        if a.kind == tour.KIND:
            raise AuthError(400, "not_supported", "A tournament account has no socket URLs.")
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
    return _out(a, email, db)


@router.put("/{account_id}/session", response_model=AccountOut)
def replace_session(account_id: int, body: SessionIn, request: Request, auth: StepUpAuth, db: DB,
                    client: ClientInfo) -> AccountOut:
    """New session frame for an existing account (step-up). The old one is overwritten; the last test is cleared.
    A tournament account never takes one."""
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.kind == tour.KIND:
        raise AuthError(400, "not_supported", "A tournament account takes no session: it runs as a dry run.")
    _store_session(request, a, _frame(body.session_frame, a.kind))
    _audit(db, "po_account_session_replaced", client, auth, a)
    db.commit()
    return _out(a, email, db)


@router.post("/{account_id}/enable", response_model=AccountOut)
def enable_account(account_id: int, body: EnableIn, auth: UserAuth, db: DB, client: ClientInfo) -> AccountOut:
    """DEMO: plain switch. REAL and TOURNAMENT: step-up AND the label typed again in `confirm`. A tournament account
    needs no session (its worker runs a dry run), but only the owner may switch it on."""
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.kind == tour.KIND:
        if auth.user.role != "owner":
            raise AuthError(403, "forbidden", "Only the owner can switch on a tournament account.")
    elif a.session_enc is None:
        raise AuthError(409, "no_session", "Add a session to this account first.")
    if a.kind in ("real", tour.KIND):
        check_recent_2fa(auth)
        if (body.confirm or "").strip() != a.label:
            what = "a REAL" if a.kind == "real" else "a tournament"
            raise AuthError(400, "confirmation_mismatch", f"Type the account name exactly to switch on {what} account.")
    if not a.enabled:
        a.enabled = True
        _audit(db, "po_account_enabled", client, auth, a)
        db.commit()
    return _out(a, email, db)


@router.post("/{account_id}/disable", response_model=AccountOut)
def disable_account(account_id: int, auth: UserAuth, db: DB, client: ClientInfo) -> AccountOut:
    """Switching off never needs 2FA."""
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.enabled:
        a.enabled = False
        _audit(db, "po_account_disabled", client, auth, a)
        db.commit()
    return _out(a, email, db)


@router.put("/{account_id}/tournament", response_model=AccountOut)
def save_tournament(account_id: int, body: TournamentIn, auth: StepUpAuth, db: DB, client: ClientInfo) -> AccountOut:
    """Change a tournament account's tournament (owner, step-up). The account's money set must still fit: a smaller
    start balance or max stake than its cost cap or base stake is refused until the Money page is changed first."""
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.kind != tour.KIND:
        raise AuthError(404, "not_found", "This is not a tournament account.")
    if auth.user.role != "owner":
        raise AuthError(403, "forbidden", "Only the owner can change a tournament account.")
    tour.check(body)
    values = money_store.current_values(money_store.latest(db, a.id))
    errors = money_rules.validate_tournament(values, body.start_balance, body.max_stake)
    if errors:
        raise AuthError(409, "money_does_not_fit", "The money settings do not fit these limits: " +
                        " ".join(errors.values()) + " Change the Money page first.")
    row = db.get(TournamentSettings, a.id, with_for_update=True)
    before = tour.out(row)
    if row is None:
        row = TournamentSettings(account_id=a.id)
        db.add(row)
    row.name, row.ref, row.start_balance = body.name, body.ref, float(body.start_balance)
    row.max_stake, row.updated_at, row.updated_by = round(float(body.max_stake), 2), clock.now(), auth.user.id
    _audit(db, "tournament_settings_saved", client, auth, a,
           before=before.model_dump(mode="json", exclude={"updated_at"}) if before else None,
           after={"name": row.name, "ref": row.ref, "start_balance": row.start_balance, "max_stake": row.max_stake})
    db.commit()
    return _out(a, email, db)


@router.delete("/{account_id}", response_model=OkOut)
def delete_account(account_id: int, auth: StepUpAuth, db: DB, client: ClientInfo) -> OkOut:
    """Deletes the account and its encrypted session (step-up). The audit log keeps who, when, label and kind."""
    a, _ = _load(db, account_id, auth.user, lock=True)
    _audit(db, "po_account_deleted", client, auth, a, label=a.label)
    db.delete(a)
    db.commit()
    return OkOut()


# ---------- real-money opt-in (docs/REAL_TRADING.md) ----------

def _real_account(db: Session, account_id: int, auth: Auth) -> tuple[PoAccount, str]:
    """A REAL account, locked, for the owner only (every real-money change also needs step-up 2FA)."""
    if auth.user.role != "owner":
        raise AuthError(403, "forbidden", "Only the owner can change real-money trading.")
    a, email = _load(db, account_id, auth.user, lock=True)
    if a.kind != real.KIND:
        raise AuthError(409, "not_real", "Real-money trading is for REAL accounts only.")
    return a, email


def _real_alert(request: Request, db: Session, a: PoAccount, key: str, title: str, body: str) -> None:
    """Alerts for the opt-in switch, committed, then sent at once (the alerts round retries a failure)."""
    now = clock.now()
    made = real.alert(db, a, key, title, body, f"{request.app.state.settings.dashboard_url.rstrip('/')}/accounts", now)
    db.commit()
    for al in made:
        deliver_one(request.app.state.sessionmaker, request.app.state.telegram, al.id, now)


@router.post("/{account_id}/real/on", response_model=AccountOut)
def real_on(account_id: int, body: RealOnIn, request: Request, auth: StepUpAuth, db: DB,
            client: ClientInfo) -> AccountOut:
    """Owner + step-up + the account label typed again. Every switch-on is a new opt-in. The account then trades
    real money with its own Money page settings, channels and Reverse. Audited `real_trading_on`, alerted."""
    a, email = _real_account(db, account_id, auth)
    if body.confirm.strip() != a.label:
        raise AuthError(400, "confirmation_mismatch", "Type the account name exactly to switch on real trading.")
    if a.session_enc is None:
        raise AuthError(409, "no_session", "Add the REAL session to this account first.")
    row = db.get(RealTrading, a.id, with_for_update=True)
    if row is not None and row.enabled:
        return _out(a, email, db)
    if row is None:
        row = RealTrading(account_id=a.id, opt_in_id=0)
        db.add(row)
    now = clock.now()
    row.enabled, row.opt_in_id = True, (row.opt_in_id or 0) + 1
    row.opted_in_at, row.opted_in_by, row.off_at, row.off_reason = now, auth.user.id, None, None
    row.updated_at, row.updated_by = now, auth.user.id
    _audit(db, "real_trading_on", client, auth, a, opt_in_id=row.opt_in_id)
    db.flush()
    _real_alert(request, db, a, f"on:{row.opt_in_id}", "REAL trading switched ON",
                f"Opt-in #{row.opt_in_id} by {auth.user.email}. The bot now trades real money with this account's "
                "Money page settings and channels. Switch it off on the Accounts page at any time.")
    return _out(a, email, db)


@router.post("/{account_id}/real/off", response_model=AccountOut)
def real_off(account_id: int, request: Request, auth: StepUpAuth, db: DB, client: ClientInfo) -> AccountOut:
    """Owner + step-up. No new ladder starts from the bot's next config pull (within about 30 s); a ladder with an
    order open lets that order run to expiry and places no further level. Audited `real_trading_off`, alerted. The
    account's own Switch off (no 2FA) stops real trading as well."""
    a, email = _real_account(db, account_id, auth)
    row = db.get(RealTrading, a.id, with_for_update=True)
    if row is None or not row.enabled:
        return _out(a, email, db)
    now = clock.now()
    row.enabled, row.off_at, row.off_reason, row.updated_at, row.updated_by = False, now, "owner", now, auth.user.id
    _audit(db, "real_trading_off", client, auth, a, opt_in_id=row.opt_in_id)
    db.flush()
    _real_alert(request, db, a, f"off:{row.opt_in_id}", "REAL trading switched OFF",
                f"Opt-in #{row.opt_in_id} ended by {auth.user.email}. No new real ladder starts; an order already open "
                "runs to its expiry and no further level is placed.")
    return _out(a, email, db)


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
