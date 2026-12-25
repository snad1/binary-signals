"""Postgres schema for the later epics (users, sessions, PO accounts, channels, settings, audit log).

Secrets (TOTP seed, PO session frame) are stored encrypted by the app; the columns hold ciphertext only.
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('owner', 'user')", name="role"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # stored lower-cased by the app, so a plain unique index is case-insensitive in practice
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    # Fernet ciphertext; set at enrolment start, trusted only once totp_confirmed_at is set
    totp_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    totp_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # last accepted 30 s time step, so the same code cannot be used twice
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class AuthSession(Base):
    """Login session: sliding idle expiry (expires_at) capped by a hard limit (absolute_expires_at).

    Only the SHA-256 of the cookie token is stored. `stage` is `mfa` (password ok, code missing), `enrol` (password
    ok, no authenticator yet) or `full`; only `full` sessions reach the app.
    """

    __tablename__ = "auth_sessions"
    __table_args__ = (CheckConstraint("stage IN ('mfa', 'enrol', 'full')", name="stage"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True,
                                          server_default=text("gen_random_uuid()"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    stage: Mapped[str] = mapped_column(String(8), nullable=False, server_default="full")
    created_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_2fa_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(400))


class Invite(Base):
    """Single-use sign-up link. Only the SHA-256 of the token is stored."""

    __tablename__ = "invites"
    __table_args__ = (CheckConstraint("role IN ('owner', 'user')", name="role"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecoveryCode(Base):
    __tablename__ = "recovery_codes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _now()
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginFailure(Base):
    """Failed password or 2FA attempts, counted per email and per IP for lockout and rate limiting."""

    __tablename__ = "login_failures"
    __table_args__ = (Index("ix_login_failures_email_hash_at", "email_hash", "at"),
                      Index("ix_login_failures_ip_at", "ip", "at"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    email_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    at: Mapped[datetime] = _now()


class PoAccount(Base):
    __tablename__ = "po_accounts"
    __table_args__ = (CheckConstraint("kind IN ('demo', 'real', 'tournament')", name="kind"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="demo")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    session_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    # SHA-256 hex of the frame's `session` value: tells sessions apart without storing anything reversible
    session_fingerprint: Mapped[str | None] = mapped_column(String(64))
    session_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # {"urls": ["wss://...", ...]}
    endpoints: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _now()
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_test_balance: Mapped[float | None] = mapped_column(Double)
    last_test_is_demo: Mapped[bool | None] = mapped_column(Boolean)
    last_test_error: Mapped[str | None] = mapped_column(String(300))


class TournamentSettings(Base):
    """A tournament account's tournament (migration 0012): its name, the tournament's own id when known, the start
    balance in T units and the max stake per order (at most po_demo.money_rules.TOURNAMENT_STAKE_HARD_MAX). One row
    per tournament account, created with it; changing it needs step-up 2FA."""

    __tablename__ = "tournament_settings"
    __table_args__ = (
        CheckConstraint("start_balance > 0", name="start_balance"),
        CheckConstraint("max_stake > 0", name="max_stake"),
    )

    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    ref: Mapped[str | None] = mapped_column(String(64))
    start_balance: Mapped[float] = mapped_column(Double, nullable=False)
    max_stake: Mapped[float] = mapped_column(Double, nullable=False)
    updated_at: Mapped[datetime] = _now()
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class RealTrading(Base):
    """A REAL account's real-money opt-in (migration 0014, docs/REAL_TRADING.md). No row = off. Only the owner
    switches it, with step-up 2FA, and every switch is audited. The account then trades with its own Money page
    settings, channels and Reverse, like a demo account. `opt_in_id` grows by one on every switch-on."""

    __tablename__ = "real_trading"
    __table_args__ = (CheckConstraint("opt_in_id >= 0", name="opt_in_id"),)

    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    opt_in_id: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    opted_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opted_in_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    off_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    off_reason: Mapped[str | None] = mapped_column(String(32))
    updated_at: Mapped[datetime] = _now()
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Channel(Base):
    """A Telegram signal source, global for all users (Epic 4).

    `peer` is what Telethon resolves (-100... channel, positive id for a user/bot chat, @name); `chat_id` is the
    recorder's bare id, unknown (NULL) for a @name until the owner adds it. Status: `onboarding` (recorded, never
    traded), `recording` (ready: accounts may trade it), `archived` (not read, never traded, data kept).
    """

    __tablename__ = "channels"
    __table_args__ = (
        CheckConstraint("status IN ('onboarding', 'recording', 'archived')", name="status"),
        CheckConstraint("format IN ('generic', 'po_signal_bot', 'custom')", name="format"),
        CheckConstraint("unmarked_otc IN ('never', 'weekend', 'always')", name="unmarked_otc"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    peer: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    tz: Mapped[str] = mapped_column(String(64), nullable=False, server_default="UTC")
    format: Mapped[str] = mapped_column(String(64), nullable=False, server_default="generic")
    # line regexes for the recorder's template step (format `custom`)
    templates: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    expiry_s: Mapped[int] = mapped_column(Integer, nullable=False, server_default="300")
    max_mg: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")
    unmarked_otc: Mapped[str] = mapped_column(String(8), nullable=False, server_default="never")
    incoming_only: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="onboarding")
    # {"enabled": bool, "command": "/start", "quiet_min": 60, "min_gap_min": 60}; bot chats only
    nudge: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChannelSample(Base):
    """A message pasted by the owner while onboarding a channel; parsed again on every read with the channel's
    current settings, so changing the timezone or format re-checks every sample."""

    __tablename__ = "channel_samples"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _now()
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AccountChannel(Base):
    """A PO account trades this channel. Only `recording` channels get rows; archiving removes them.

    `reverse` (migration 0013): the bot trades this channel's signals in the opposite direction on this account.
    Owner only, with step-up; read by the bot for new ladders only. Switching trading off drops the row, so a channel
    switched on again starts with reverse off.

    `instant` (migration 0015): the bot places this channel's first order on this account as soon as it sees the
    signal, not at its entry time. Same permissions and life cycle as `reverse`."""

    __tablename__ = "po_account_channels"

    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), primary_key=True,
                                            index=True)
    created_at: Mapped[datetime] = _now()
    reverse: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    instant: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


class Setting(Base):
    __tablename__ = "settings"

    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)


class MoneySettings(Base):
    """One saved version of a PO account's money and Martingale settings (Epic 5). Rows are never updated: the
    highest `version` is the current set, older rows are the history. No row means the defaults
    (app/money/rules.py). The bot applies a version to ladders that start after it (Epic 8)."""

    __tablename__ = "money_settings"
    __table_args__ = (
        UniqueConstraint("account_id", "version"),
        CheckConstraint("source IN ('dashboard', 'import')", name="source"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # the full value set (keys of app/money/rules.py DEFAULTS), not a delta
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    changed: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="dashboard")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now()


class BotControl(Base):
    """One saved version of a PO account's desired bot control state (Epic 6): may the bot start new ladders,
    should it stop once the running ones finish, and the last request to clear a HALT. Rows are never updated by
    the dashboard: the highest `version` is the current state, older rows are the history. No row means
    "running normally". The bot (Epic 8, dashboard mode) reads the newest row and the backend sets `applied_at`
    when the bot reports it applied that version."""

    __tablename__ = "bot_controls"
    __table_args__ = (
        UniqueConstraint("account_id", "version"),
        CheckConstraint("action IN ('pause', 'resume', 'stop_after_current', 'clear_halt')", name="action"),
        CheckConstraint("new_ladders IN ('allowed', 'paused')", name="new_ladders"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    new_ladders: Mapped[str] = mapped_column(String(16), nullable=False, server_default="allowed")
    stop_after_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    halt_clear_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now()
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # when this request was confirmed with 2FA (step-up); the bot only clears a HALT for a confirmed request
    step_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LadderControl(Base):
    """One request about one ladder from the Live page: `cancel` (a scheduled or holding ladder), `stop_after_level`
    (finish the order in flight, then no next level) or `continue` (undo it). Rows are only appended; the newest row
    per (account, ladder) is the wanted state. `version` counts per account; the bot reports the newest version it
    applied, which sets `applied_at`. `ladder_id` is the id in that account's po_demo.db."""

    __tablename__ = "ladder_controls"
    __table_args__ = (
        UniqueConstraint("account_id", "version"),
        CheckConstraint("action IN ('cancel', 'stop_after_level', 'continue')", name="action"),
        Index("ix_ladder_controls_account_ladder", "account_id", "ladder_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    ladder_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now()
    step_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BotToken(Base):
    """The token the demo bot of one PO account uses on the internal bot API (Epic 8). Only its SHA-256 is stored;
    the CLI prints the token once. One per account: a new one replaces the old (rotation)."""

    __tablename__ = "bot_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), nullable=False,
                                            unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = _now()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BotStatus(Base):
    """The newest status report of the bot running a PO account (Epic 8): one row per account, replaced on every
    report. `received_at` is the dashboard's clock; `mismatch_since` is when the bot's applied config first differed
    from the newest saved one."""

    __tablename__ = "bot_status"

    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_utc: Mapped[float | None] = mapped_column(Double)
    connected: Mapped[bool] = mapped_column(Boolean, nullable=False)
    demo_verified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    balance: Mapped[float | None] = mapped_column(Double)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    halted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    halt_reason: Mapped[str | None] = mapped_column(String(300))
    applied_version: Mapped[str | None] = mapped_column(String(64))
    applied_money_version: Mapped[int | None] = mapped_column(Integer)
    applied_control_version: Mapped[int | None] = mapped_column(Integer)
    running: Mapped[int | None] = mapped_column(Integer)
    scheduled: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(300))
    bot_version: Mapped[str | None] = mapped_column(String(32))
    mismatch_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Epic 8 phase B: today's (UTC) realised P&L and which daily limit stopped new ladders, if any
    daily_pnl: Mapped[float | None] = mapped_column(Double)
    daily_stop: Mapped[str | None] = mapped_column(String(16))
    # tournament workers (migration 0012): "dry" or "live", and the tournament guard's reason when it tripped
    mode: Mapped[str | None] = mapped_column(String(8))
    tournament_guard: Mapped[str | None] = mapped_column(String(300))
    # real-money workers (migration 0014): verified, opt-in, refusal, today's P&L
    real: Mapped[dict | None] = mapped_column(JSONB)


class SupervisorToken(Base):
    """The po-demo supervisor's token on the internal bot API (Epic 8 phase B). It may only list the accounts and
    get a worker token per switched-on DEMO account. One at a time: a new one replaces the old. SHA-256 only."""

    __tablename__ = "supervisor_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = _now()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerToken(Base):
    """The token of the supervisor's worker for one PO account (Epic 8 phase B): the same rights as that account's
    bot token (config, status, session). Issued to the supervisor on every worker start, which replaces the
    previous one. SHA-256 only, deleted with the account."""

    __tablename__ = "worker_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), nullable=False,
                                            unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = _now()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecorderToken(Base):
    """The signal recorder's token on the internal bot API (Epic 9): it may only read the channel list the recorder
    records (with the nudge settings). One at a time: a new one replaces the old. SHA-256 only."""

    __tablename__ = "recorder_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = _now()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StatsEpoch(Base):
    """A "Start fresh stats" (migration 0016): from `started_at` on, the dashboard's default figures for the account
    (`account_id` NULL: every account) start here; earlier ladders stay in the archive periods. Trade data is never
    changed. Owner only, step-up 2FA, audited; undo sets `removed_at` on the newest one of its scope, which merges its
    period back into the one before."""

    __tablename__ = "stats_epochs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    label: Mapped[str | None] = mapped_column(String(80))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_at", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(400))
    at: Mapped[datetime] = _now()
