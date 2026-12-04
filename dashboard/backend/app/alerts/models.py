"""Postgres tables of the Alerts epic (migration 0010).

Kept out of app/models.py so the shared schema file stays untouched; migrations/env.py and app.main import this
module, so the tables are part of `Base.metadata` wherever the app or Alembic runs.
"""
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..models import Base, _now


class AlertRule(Base):
    """One user's setting for one rule on one PO account. No row means the rule's default (app/alerts/rules.py),
    which is on only for the account's own user."""

    __tablename__ = "alert_rules"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), primary_key=True,
                                            index=True)
    rule: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    threshold: Mapped[float | None] = mapped_column(Double)
    updated_at: Mapped[datetime] = _now()


class AlertState(Base):
    """De-duplication: one row per (user, account, rule, condition key). `fired_at` NULL = seen but not yet held
    for the rule's minimum time; `resolved_at` set = cleared (or a one-off event that was sent)."""

    __tablename__ = "alert_state"
    __table_args__ = (UniqueConstraint("user_id", "account_id", "rule", "key"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("po_accounts.id", ondelete="CASCADE"), nullable=False,
                                            index=True)
    rule: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Alert(Base):
    """An alert as the user sees it in the dashboard, with what happened to its Telegram copy."""

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint("kind IN ('fire', 'resolve', 'test')", name="kind"),
        CheckConstraint("telegram IN ('pending', 'sent', 'failed', 'not_linked', 'quiet', 'rate_limited', 'off')",
                        name="telegram"),
        Index("ix_alerts_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("po_accounts.id", ondelete="SET NULL"), index=True)
    rule: Mapped[str | None] = mapped_column(String(32))
    key: Mapped[str | None] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    link: Mapped[str | None] = mapped_column(String(300))
    telegram: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = _now()
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AlertUser(Base):
    """A user's alert delivery settings: the linked Telegram chat, quiet hours (minutes after local midnight in
    `tz`; start == end or NULL = none) and the Telegram rate limit."""

    __tablename__ = "alert_users"
    __table_args__ = (CheckConstraint("telegram_linked_via IN ('code', 'owner')", name="telegram_linked_via"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_linked_via: Mapped[str | None] = mapped_column(String(8))
    quiet_start: Mapped[int | None] = mapped_column(Integer)
    quiet_end: Mapped[int | None] = mapped_column(Integer)
    tz: Mapped[str] = mapped_column(String(64), nullable=False, server_default="UTC")
    max_per_hour: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("20"))
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AlertLinkCode(Base):
    """The one-time code a user sends to the alerts bot to link their chat. SHA-256 only, one per user."""

    __tablename__ = "alert_link_codes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
