"""/api/alerts: rule settings per PO account, delivery settings, Telegram linking, the in-app list and a test alert.

Scoping: rules are per user and account; a user reaches only their own accounts, the owner every account (another
user's account answers 404). The list, the delivery settings and the chat link are always the caller's own; only
the owner may set another user's chat id, with a fresh 2FA code. Rule changes and every linking step are audited
(chat ids with the last 4 digits only).
"""
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.orm import Session

from .. import clock
from ..auth.core import AuthError, audit
from ..auth.deps import DB, Auth, ClientInfo, OwnerAuth, StepUpAuth, UserAuth, owned
from ..models import PoAccount, User
from . import linking
from .engine import add_alert, deliver_one
from .models import Alert, AlertRule
from .rules import BY_KEY, RULES, check_threshold, effective
from .schemas import (
    AlertList,
    AlertOut,
    AlertsMeta,
    LinkCodeOut,
    OwnerChatIn,
    PrefsIn,
    PrefsOut,
    ReadIn,
    RuleAccount,
    RuleMeta,
    RuleOut,
    RulesIn,
    RulesOut,
    TelegramLink,
    TelegramMeta,
    UnreadOut,
)

router = APIRouter(prefix="/api/alerts", tags=["alerts"])

TEST_MIN_INTERVAL = timedelta(seconds=60)
LIST_LIMIT = 100
MAX_PER_HOUR = (1, 60)


def _telegram_meta(request: Request) -> TelegramMeta:
    s = request.app.state.settings
    return TelegramMeta(configured=request.app.state.telegram is not None,
                        bot_username=(s.telegram_bot_username or "").lstrip("@") or None)


@router.get("/meta", response_model=AlertsMeta)
def meta(request: Request, auth: UserAuth) -> AlertsMeta:
    """The rule catalogue with defaults and limits, and whether the Telegram bot is set up."""
    return AlertsMeta(
        rules=[RuleMeta(key=r.key, label=r.label, help=r.help, default_on=r.default_on,
                        threshold_label=r.threshold_label, unit=r.unit, default=r.default, min=r.min, max=r.max,
                        integer=r.integer) for r in RULES],
        telegram=_telegram_meta(request), link_code_ttl_s=int(linking.LINK_CODE_TTL.total_seconds()),
        test_min_interval_s=int(TEST_MIN_INTERVAL.total_seconds()), max_per_hour=MAX_PER_HOUR, list_limit=LIST_LIMIT)


def _account(db: Session, auth: Auth, account_id: int) -> tuple[PoAccount, str]:
    q = owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id)
              .where(PoAccount.id == account_id), PoAccount, auth.user)
    row = db.execute(q).first()
    if row is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    return row[0], row[1]


def _saved(db: Session, user_id: int, account_id: int) -> dict[str, tuple[bool, float | None]]:
    return {r.rule: (r.enabled, r.threshold) for r in db.scalars(select(AlertRule).where(
        AlertRule.user_id == user_id, AlertRule.account_id == account_id))}


def _rules_out(db: Session, auth: Auth, a: PoAccount, email: str) -> RulesOut:
    eff = effective(_saved(db, auth.user.id, a.id), a.user_id == auth.user.id)
    return RulesOut(
        account=RuleAccount(id=a.id, label=a.label, kind=a.kind, enabled=a.enabled, user_email=email,
                            is_mine=a.user_id == auth.user.id),
        rules=[RuleOut(rule=r.key, enabled=eff[r.key].enabled, threshold=eff[r.key].threshold,
                       is_default=eff[r.key].is_default) for r in RULES])


@router.get("/rules", response_model=RulesOut)
def get_rules(auth: UserAuth, db: DB, account_id: int = Query(..., description="PO account")) -> RulesOut:
    """The caller's rules for one account (saved values, else the defaults)."""
    a, email = _account(db, auth, account_id)
    return _rules_out(db, auth, a, email)


@router.put("/rules/{account_id}", response_model=RulesOut)
def put_rules(account_id: int, body: RulesIn, auth: UserAuth, db: DB, client: ClientInfo) -> RulesOut:
    """Saves the given rules for the caller on this account (the others keep their values). Audited with the
    before and after of each changed rule."""
    a, email = _account(db, auth, account_id)
    before = effective(_saved(db, auth.user.id, a.id), a.user_id == auth.user.id)
    seen, changes = set(), []
    for r in body.rules:
        if r.rule not in BY_KEY:
            raise AuthError(422, "unknown_rule", f"Unknown alert rule: {r.rule[:32]}.")
        if r.rule in seen:
            raise AuthError(422, "duplicate_rule", f"{BY_KEY[r.rule].label} is listed twice.")
        seen.add(r.rule)
        try:
            thr = check_threshold(r.rule, r.threshold)
        except ValueError as e:
            raise AuthError(422, "bad_threshold", str(e)) from None
        row = db.get(AlertRule, (auth.user.id, a.id, r.rule), with_for_update=True)
        if row is None:
            row = AlertRule(user_id=auth.user.id, account_id=a.id, rule=r.rule, enabled=r.enabled, threshold=thr)
            db.add(row)
        row.enabled, row.threshold, row.updated_at = r.enabled, thr, clock.now()
        old = before[r.rule]
        if (old.enabled, old.threshold) != (r.enabled, thr) or old.is_default:
            changes.append({"rule": r.rule, "before": {"enabled": old.enabled, "threshold": old.threshold},
                            "after": {"enabled": r.enabled, "threshold": thr}})
    if changes:
        audit(db, "alert_rules_changed", client, auth.user.id, account=a.id, account_user=a.user_id,
              changes=changes)
    db.commit()
    return _rules_out(db, auth, a, email)


def _hhmm(m: int | None) -> str | None:
    return None if m is None else f"{m // 60:02d}:{m % 60:02d}"


def _minutes(s: str | None) -> int | None:
    if s is None:
        return None
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def _prefs_out(request: Request, db: Session, user_id: int) -> PrefsOut:
    p = linking.prefs(db, user_id)
    tg = _telegram_meta(request)
    return PrefsOut(
        telegram=TelegramLink(configured=tg.configured, bot_username=tg.bot_username,
                              linked=p.telegram_chat_id is not None, chat=linking.mask_chat(p.telegram_chat_id),
                              linked_at=p.telegram_linked_at, via=p.telegram_linked_via),
        quiet_start=_hhmm(p.quiet_start), quiet_end=_hhmm(p.quiet_end), tz=p.tz, max_per_hour=p.max_per_hour)


@router.get("/prefs", response_model=PrefsOut)
def get_prefs(request: Request, auth: UserAuth, db: DB) -> PrefsOut:
    out = _prefs_out(request, db, auth.user.id)
    db.commit()
    return out


@router.put("/prefs", response_model=PrefsOut)
def put_prefs(body: PrefsIn, request: Request, auth: UserAuth, db: DB, client: ClientInfo) -> PrefsOut:
    """Quiet hours (both times or neither), their time zone and the Telegram rate limit."""
    if (body.quiet_start is None) != (body.quiet_end is None):
        raise AuthError(422, "bad_quiet_hours", "Set both the start and the end of the quiet hours, or neither.")
    try:
        ZoneInfo(body.tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise AuthError(422, "bad_tz", "Unknown time zone; use a name like Europe/Berlin or UTC.") from None
    p = linking.prefs(db, auth.user.id, lock=True)
    before = {"quiet_start": _hhmm(p.quiet_start), "quiet_end": _hhmm(p.quiet_end), "tz": p.tz,
              "max_per_hour": p.max_per_hour}
    p.quiet_start, p.quiet_end = _minutes(body.quiet_start), _minutes(body.quiet_end)
    p.tz, p.max_per_hour = body.tz, body.max_per_hour
    after = {"quiet_start": body.quiet_start, "quiet_end": body.quiet_end, "tz": body.tz,
             "max_per_hour": body.max_per_hour}
    if before != after:
        audit(db, "alert_prefs_changed", client, auth.user.id, before=before, after=after)
    db.commit()
    return _prefs_out(request, db, auth.user.id)


@router.post("/telegram/code", response_model=LinkCodeOut)
def link_code(request: Request, auth: UserAuth, db: DB, client: ClientInfo) -> LinkCodeOut:
    """A one-time code to send to the alerts bot (valid LINK_CODE_TTL; a new one replaces the last)."""
    tg = _telegram_meta(request)
    if not tg.configured:
        raise AuthError(409, "telegram_off", "The Telegram alerts bot is not set up on this dashboard yet.")
    code, expires = linking.new_code(db, auth.user.id, clock.now())
    audit(db, "alert_link_code_created", client, auth.user.id, expires_at=expires.isoformat())
    db.commit()
    link = f"https://t.me/{tg.bot_username}?start={code}" if tg.bot_username else None
    return LinkCodeOut(code=code, expires_at=expires, link=link)


@router.delete("/telegram", response_model=PrefsOut)
def unlink(request: Request, auth: UserAuth, db: DB, client: ClientInfo) -> PrefsOut:
    """Stops Telegram alerts for the caller (the in-app list keeps working)."""
    p = linking.prefs(db, auth.user.id, lock=True)
    if p.telegram_chat_id is not None:
        audit(db, "alert_telegram_unlinked", client, auth.user.id, chat=linking.mask_chat(p.telegram_chat_id))
        p.telegram_chat_id, p.telegram_linked_at, p.telegram_linked_via = None, None, None
    db.commit()
    return _prefs_out(request, db, auth.user.id)


@router.put("/users/{user_id}/telegram", response_model=PrefsOut)
def owner_set_chat(user_id: int, body: OwnerChatIn, request: Request, auth: OwnerAuth, _: StepUpAuth, db: DB,
                   client: ClientInfo) -> PrefsOut:
    """The owner sets (or clears) a user's chat id by hand, with a fresh 2FA code. For a user who cannot use the
    code flow; the bot still only writes to this one chat."""
    if db.get(User, user_id) is None:
        raise AuthError(404, "not_found", "No such user.")
    p = linking.prefs(db, user_id, lock=True)
    old = p.telegram_chat_id
    p.telegram_chat_id = body.chat_id
    p.telegram_linked_at = clock.now() if body.chat_id is not None else None
    p.telegram_linked_via = "owner" if body.chat_id is not None else None
    audit(db, "alert_telegram_set_by_owner", client, auth.user.id, target_user=user_id,
          before=linking.mask_chat(old), after=linking.mask_chat(body.chat_id))
    db.commit()
    return _prefs_out(request, db, user_id)


def _out(a: Alert) -> AlertOut:
    return AlertOut(id=a.id, account_id=a.account_id, rule=a.rule, kind=a.kind, title=a.title, body=a.body,
                    link=a.link, telegram=a.telegram, created_at=a.created_at, read_at=a.read_at)


def _unread(db: Session, user_id: int) -> int:
    return db.scalar(select(func.count()).select_from(Alert).where(Alert.user_id == user_id,
                                                                   Alert.read_at.is_(None))) or 0


@router.get("", response_model=AlertList)
def list_alerts(auth: UserAuth, db: DB, limit: int = Query(LIST_LIMIT, ge=1, le=500),
                before: int | None = Query(None, ge=1)) -> AlertList:
    """The caller's alerts, newest first, `limit` (default LIST_LIMIT) at a time, with the unread count. Page with
    `before=<id of the last alert seen>`: the next page continues after it in the same (time, id) order, which the
    (user_id, created_at) index serves."""
    q = select(Alert).where(Alert.user_id == auth.user.id)
    if before is not None:
        at = db.scalar(select(Alert.created_at).where(Alert.id == before, Alert.user_id == auth.user.id))
        if at is None:
            return AlertList(unread=_unread(db, auth.user.id), items=[])
        q = q.where(tuple_(Alert.created_at, Alert.id) < tuple_(at, before))
    rows = db.scalars(q.order_by(Alert.created_at.desc(), Alert.id.desc()).limit(limit)).all()
    return AlertList(unread=_unread(db, auth.user.id), items=[_out(a) for a in rows])


@router.post("/read", response_model=UnreadOut)
def mark_read(body: ReadIn, auth: UserAuth, db: DB) -> UnreadOut:
    """Marks the given alerts (or all) of the caller as read; ids of other users' alerts are ignored."""
    q = update(Alert).where(Alert.user_id == auth.user.id, Alert.read_at.is_(None))
    if not body.all:
        if not body.ids:
            return UnreadOut(unread=_unread(db, auth.user.id))
        q = q.where(Alert.id.in_(body.ids))
    db.execute(q.values(read_at=clock.now()))
    db.commit()
    return UnreadOut(unread=_unread(db, auth.user.id))


@router.post("/test", response_model=AlertOut)
def test_alert(request: Request, auth: UserAuth, db: DB) -> AlertOut:
    """A test alert to the caller's list and linked chat, at most once per TEST_MIN_INTERVAL. Quiet hours and the
    hourly limit apply as for real alerts."""
    now = clock.now()
    p = linking.prefs(db, auth.user.id, lock=True)
    if p.last_test_at is not None and now - p.last_test_at < TEST_MIN_INTERVAL:
        wait = int((TEST_MIN_INTERVAL - (now - p.last_test_at)).total_seconds()) + 1
        raise AuthError(429, "test_too_soon", f"Wait {wait} s before sending another test alert.")
    p.last_test_at = now
    url = f"{request.app.state.settings.dashboard_url.rstrip('/')}/alerts"
    a = add_alert(db, request.app.state.telegram, auth.user.id, None, None, None, "test", "Test alert",
                  "This is a test from the binary-signals dashboard. Real alerts look like this.", url, now)
    db.commit()
    deliver_one(request.app.state.sessionmaker, request.app.state.telegram, a.id, now)
    db.refresh(a)
    return _out(a)
