"""The alerts evaluator: one round over every switched-on PO account, de-duplicated per user, then delivery.

For each (user, account) with a switched-on rule it builds the account's facts once (read-only snapshot copies and
the bot's newest status report), evaluates the rules (conditions.py) and keeps `alert_state` in step:
- a new condition is remembered and fires once it has held for the rule's minimum time;
- a fired condition fires nothing more until it clears, then one "resolved" alert goes out (one-off events such as
  a full loss never resolve and never repeat);
- a condition that clears before it fired, a rule switched off, or a switched-off account closes silently;
- rules whose data could not be read this round are left as they are, so a failed copy never "resolves" anything.
Each alert lands in the in-app list; its Telegram copy goes out unless the user has no linked chat, is in quiet
hours or already got `max_per_hour` Telegram messages in the last hour (then it stays in the dashboard only).
"""
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from .. import clock
from ..botapi.payload import build_config
from ..live import status as st
from ..live.data import AccountSnapshots, account_db_path, belongs_to, copied_chats
from ..models import BotStatus, PoAccount, User
from ..settings import Settings
from ..snapshot import Snapshot, SourceUnavailable
from .conditions import Facts, Result, StatusFacts, evaluate, resolved_text
from .models import Alert, AlertLinkCode, AlertRule, AlertState, AlertUser
from .rules import EVENT_RULES, effective
from .telegram import TelegramClient, TelegramError

log = logging.getLogger(__name__)

PENDING_MAX_AGE = timedelta(minutes=10)
KEEP_ALERTS = timedelta(days=90)
KEEP_RESOLVED_STATE = timedelta(days=30)


def in_quiet_hours(start: int | None, end: int | None, tz: str, now: datetime) -> bool:
    """True when `now` falls in the user's quiet window [start, end) (minutes after local midnight; the window may
    wrap past midnight). No window, or start == end: never quiet."""
    if start is None or end is None or start == end:
        return False
    try:
        local = now.astimezone(ZoneInfo(tz))
    except (ZoneInfoNotFoundError, ValueError):
        local = now
    m = local.hour * 60 + local.minute
    return start <= m < end if start < end else (m >= start or m < end)


def telegram_route(db: Session, client: TelegramClient | None, p: AlertUser | None, now: datetime) -> str:
    """What happens to an alert's Telegram copy: `pending` (send it) or why not."""
    if client is None:
        return "off"
    if p is None or p.telegram_chat_id is None:
        return "not_linked"
    if in_quiet_hours(p.quiet_start, p.quiet_end, p.tz, now):
        return "quiet"
    sent = db.scalar(select(func.count()).select_from(Alert).where(
        Alert.user_id == p.user_id, Alert.telegram.in_(("pending", "sent")),
        Alert.created_at > now - timedelta(hours=1)))
    return "rate_limited" if sent >= p.max_per_hour else "pending"


def add_alert(db: Session, client: TelegramClient | None, user_id: int, account_id: int | None, rule: str | None,
              key: str | None, kind: str, title: str, body: str, link: str, now: datetime,
              force: bool = False) -> Alert:
    """Records one alert for the user and decides its Telegram route (sending happens after the commit). `force`
    (real-money alerts): sent whenever the user has a linked chat, whatever the quiet hours and hourly cap, and also
    from a process without a Telegram client (the backend's delivery round sends it)."""
    p = db.get(AlertUser, user_id)
    if force:
        route = "pending" if p is not None and p.telegram_chat_id is not None else "not_linked"
    else:
        route = telegram_route(db, client, p, now)
    a = Alert(user_id=user_id, account_id=account_id, rule=rule, key=key, kind=kind, title=title[:200], body=body,
              link=link[:300], telegram=route, created_at=now)
    db.add(a)
    db.flush()
    return a


def message_text(a: Alert) -> str:
    return f"{a.title}\n\n{a.body}" + (f"\n\n{a.link}" if a.link else "")


def deliver(maker: sessionmaker, client: TelegramClient | None, now: datetime) -> dict[str, int]:
    """Sends every pending Telegram copy (those older than PENDING_MAX_AGE, left by a crash, are marked failed).
    Without a Telegram client the pending ones (queued by the bot API, which has none) are marked off."""
    out = {"sent": 0, "failed": 0}
    if client is None:
        with maker() as db:
            for a in db.scalars(select(Alert).where(Alert.telegram == "pending")):
                a.telegram = "off"
            db.commit()
        return out
    with maker() as db:
        ids = db.scalars(select(Alert.id).where(Alert.telegram == "pending").order_by(Alert.id)).all()
    for aid in ids:
        status = deliver_one(maker, client, aid, now)
        if status in out:
            out[status] += 1
    return out


def deliver_one(maker: sessionmaker, client: TelegramClient | None, alert_id: int, now: datetime) -> str | None:
    """Sends one pending alert to the user's linked chat; returns its new Telegram status (None: not pending)."""
    with maker() as db:
        a = db.get(Alert, alert_id, with_for_update=True)
        if a is None or a.telegram != "pending":
            return None
        p = db.get(AlertUser, a.user_id)
        if client is None or p is None or p.telegram_chat_id is None:
            a.telegram = "off" if client is None else "not_linked"
        elif a.created_at < now - PENDING_MAX_AGE:
            a.telegram = "failed"
        else:
            try:
                client.send_message(p.telegram_chat_id, message_text(a))
                a.telegram = "sent"
            except TelegramError as e:
                log.warning("alert %s: %s", a.id, e)
                a.telegram = "failed"
        status = a.telegram
        db.commit()
        return status


@dataclass
class Target:
    account: PoAccount
    user_id: int
    is_account_user: bool
    saved: dict[str, tuple[bool, float | None]]


class Evaluator:
    """One instance per backend process; `run_once` is the whole round (the runner calls it every interval)."""

    def __init__(self, settings: Settings, maker: sessionmaker, po_accounts: AccountSnapshots, signals: Snapshot,
                 client: TelegramClient | None):
        self.settings, self.maker, self.po_accounts, self.signals, self.client = (
            settings, maker, po_accounts, signals, client)

    # ---- facts ----

    def facts(self, db: Session, a: PoAccount, now_ts: float) -> Facts:
        f = Facts(account_id=a.id, label=a.label, kind=a.kind)
        path = account_db_path(self.settings, a.id)
        if path is not None:
            f.halt_file = st.halted(path)
            try:
                copy = self.po_accounts.for_path(a.id, path).get()
                if belongs_to(copy, a.id, self.settings):
                    f.bot, f.bot_state = st.read_bot(copy, now_ts), "ok"
            except (SourceUnavailable, sqlite3.Error) as e:
                log.warning("alerts: bot data of account %s unreadable: %s", a.id, type(e).__name__)
                f.bot_state = "unreadable"
        if f.bot is not None:
            try:
                copied = copied_chats(db, a.id)
                chats = f.bot.chat_ids if copied is None else copied
                f.newest_signal = st.newest_signal(self.signals.get(), chats, scoped=copied is not None)
                f.signals_ok = True
            except (SourceUnavailable, sqlite3.Error):
                f.signals_ok = False
        row = db.get(BotStatus, a.id)
        if row is not None:
            f.status = StatusFacts(
                received_at=row.received_at.timestamp(), connected=row.connected, demo_verified=row.demo_verified,
                balance=row.balance, halted=row.halted, halt_reason=row.halt_reason,
                applied_version=row.applied_version,
                mismatch_since=row.mismatch_since.timestamp() if row.mismatch_since else None,
                daily_stop=row.daily_stop, daily_pnl=row.daily_pnl, mode=row.mode,
                tournament_guard=row.tournament_guard,
                real_verified=bool(isinstance(row.real, dict) and row.real.get("verified") is True))
            f.latest_version = build_config(db, a)["version"]
        return f

    # ---- targets ----

    def targets(self, db: Session) -> tuple[list[Target], set[tuple[int, int]]]:
        """Every (user, account) to evaluate, and the (user, account) pairs whose open alerts must close silently
        (account switched off or deleted from the user's reach, user disabled)."""
        accounts = {a.id: a for a in db.scalars(select(PoAccount).order_by(PoAccount.id))}
        users = {u.id: u for u in db.scalars(select(User))}
        saved: dict[tuple[int, int], dict[str, tuple[bool, float | None]]] = {}
        for r in db.scalars(select(AlertRule)):
            saved.setdefault((r.user_id, r.account_id), {})[r.rule] = (r.enabled, r.threshold)
        pairs = set(saved) | {(a.user_id, a.id) for a in accounts.values()}
        out, close = [], set()
        for uid, aid in sorted(pairs):
            a, u = accounts.get(aid), users.get(uid)
            if a is None or u is None:
                continue
            allowed = u.role == "owner" or a.user_id == u.id
            if not a.enabled or u.disabled_at is not None or not allowed:
                close.add((uid, aid))
                continue
            out.append(Target(a, uid, a.user_id == uid, saved.get((uid, aid), {})))
        return out, close

    # ---- state ----

    def reconcile(self, db: Session, t: Target, res: Result, enabled: set[str], now: datetime) -> list[Alert]:
        a, now_ts = t.account, now.timestamp()
        link = f"{self.settings.dashboard_url.rstrip('/')}/live"
        rows = {(r.rule, r.key): r for r in db.scalars(select(AlertState).where(
            AlertState.user_id == t.user_id, AlertState.account_id == a.id))}
        made: list[Alert] = []
        active = set()
        for c in res.conditions:
            active.add((c.rule, c.key))
            row = rows.get((c.rule, c.key))
            if row is None:
                row = AlertState(user_id=t.user_id, account_id=a.id, rule=c.rule, key=c.key, first_seen_at=now,
                                 last_seen_at=now)
                db.add(row)
                rows[(c.rule, c.key)] = row
            elif row.resolved_at is not None:
                if c.rule in EVENT_RULES:
                    continue
                row.first_seen_at, row.fired_at, row.resolved_at = now, None, None
            row.last_seen_at = now
            start = c.since if c.since is not None else row.first_seen_at.timestamp()
            if row.fired_at is None and now_ts - start >= c.min_s:
                row.fired_at = now
                if c.rule in EVENT_RULES:
                    row.resolved_at = now
                made.append(add_alert(db, self.client, t.user_id, a.id, c.rule, c.key, "fire", c.title, c.body,
                                      link, now))
        for (rule, key), row in rows.items():
            if row.resolved_at is not None or (rule, key) in active:
                continue
            if rule not in enabled:
                row.resolved_at = now
                continue
            if rule not in res.checked and f"{rule}:{key}" not in res.checked:
                continue
            if row.fired_at is None:
                db.delete(row)
                continue
            row.resolved_at = now
            title, body = resolved_text(rule, key, a.label)
            made.append(add_alert(db, self.client, t.user_id, a.id, rule, key, "resolve", title, body, link, now))
        return made

    def close_silently(self, db: Session, pairs: set[tuple[int, int]], now: datetime) -> None:
        for uid, aid in pairs:
            for row in db.scalars(select(AlertState).where(AlertState.user_id == uid, AlertState.account_id == aid,
                                                           AlertState.resolved_at.is_(None))):
                row.resolved_at = now

    # ---- round ----

    def run_once(self, now: datetime | None = None) -> dict[str, int]:
        """Evaluates every target, commits, then sends the Telegram copies. Returns counts for logs and tests."""
        now = now or clock.now()
        now_ts = now.timestamp()
        stats = {"targets": 0, "alerts": 0}
        with self.maker() as db:
            targets, close = self.targets(db)
            self.close_silently(db, close, now)
            facts: dict[int, Facts] = {}
            for t in targets:
                eff = effective(t.saved, t.is_account_user)
                enabled = {k for k, r in eff.items() if r.enabled}
                if not enabled:
                    self.reconcile(db, t, Result(), enabled, now)
                    continue
                stats["targets"] += 1
                if t.account.id not in facts:
                    facts[t.account.id] = self.facts(db, t.account, now_ts)
                res = evaluate(facts[t.account.id], eff, now_ts)
                stats["alerts"] += len(self.reconcile(db, t, res, enabled, now))
            db.commit()
        stats.update(deliver(self.maker, self.client, now))
        return stats

    def prune(self, now: datetime | None = None) -> None:
        """Drops alerts older than KEEP_ALERTS, closed conditions older than KEEP_RESOLVED_STATE and stale codes."""
        now = now or clock.now()
        with self.maker() as db:
            db.execute(delete(Alert).where(Alert.created_at < now - KEEP_ALERTS))
            db.execute(delete(AlertState).where(AlertState.resolved_at < now - KEEP_RESOLVED_STATE))
            db.execute(delete(AlertLinkCode).where(AlertLinkCode.expires_at < now - timedelta(days=1)))
            db.commit()
