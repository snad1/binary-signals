"""alert_rules, alert_state, alerts, alert_users, alert_link_codes: the Alerts epic

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-04

Five new tables; no existing table or row changes. `alert_rules` holds a user's per-account rule settings (no row =
the default), `alert_state` de-duplicates conditions until they clear, `alerts` is the in-app list with each alert's
Telegram delivery status, `alert_users` the linked Telegram chat, quiet hours and rate limit, and `alert_link_codes`
the SHA-256 of the one-time linking codes. Downgrade drops all five (alert history and chat links are lost).
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = True, default: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     server_default=sa.func.now() if default else None)


def _fk(table: str, col: str, ref: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([col], [f"{ref}.id"], name=f"fk_{table}_{col}_{ref}", ondelete=ondelete)


def upgrade() -> None:
    op.create_table(
        "alert_rules",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("rule", sa.String(32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("threshold", sa.Double()),
        _ts("updated_at", nullable=False, default=True),
        sa.PrimaryKeyConstraint("user_id", "account_id", "rule", name="pk_alert_rules"),
        _fk("alert_rules", "user_id", "users", "CASCADE"),
        _fk("alert_rules", "account_id", "po_accounts", "CASCADE"),
    )
    op.create_index("ix_alert_rules_account_id", "alert_rules", ["account_id"])
    op.create_table(
        "alert_state",
        sa.Column("id", sa.BigInteger()),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("rule", sa.String(32), nullable=False),
        sa.Column("key", sa.String(120), nullable=False),
        _ts("first_seen_at", nullable=False),
        _ts("last_seen_at", nullable=False),
        _ts("fired_at"),
        _ts("resolved_at"),
        sa.PrimaryKeyConstraint("id", name="pk_alert_state"),
        sa.UniqueConstraint("user_id", "account_id", "rule", "key", name="uq_alert_state_user_id"),
        _fk("alert_state", "user_id", "users", "CASCADE"),
        _fk("alert_state", "account_id", "po_accounts", "CASCADE"),
    )
    op.create_index("ix_alert_state_account_id", "alert_state", ["account_id"])
    op.create_table(
        "alerts",
        sa.Column("id", sa.BigInteger()),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.BigInteger()),
        sa.Column("rule", sa.String(32)),
        sa.Column("key", sa.String(120)),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("link", sa.String(300)),
        sa.Column("telegram", sa.String(16), nullable=False),
        _ts("created_at", nullable=False, default=True),
        _ts("read_at"),
        sa.PrimaryKeyConstraint("id", name="pk_alerts"),
        sa.CheckConstraint("kind IN ('fire', 'resolve', 'test')", name="ck_alerts_kind"),
        sa.CheckConstraint("telegram IN ('pending', 'sent', 'failed', 'not_linked', 'quiet', 'rate_limited', 'off')",
                           name="ck_alerts_telegram"),
        _fk("alerts", "user_id", "users", "CASCADE"),
        _fk("alerts", "account_id", "po_accounts", "SET NULL"),
    )
    op.create_index("ix_alerts_user_id_created_at", "alerts", ["user_id", "created_at"])
    op.create_index("ix_alerts_account_id", "alerts", ["account_id"])
    op.create_table(
        "alert_users",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("telegram_chat_id", sa.BigInteger()),
        _ts("telegram_linked_at"),
        sa.Column("telegram_linked_via", sa.String(8)),
        sa.Column("quiet_start", sa.Integer()),
        sa.Column("quiet_end", sa.Integer()),
        sa.Column("tz", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("max_per_hour", sa.Integer(), nullable=False, server_default=sa.text("20")),
        _ts("last_test_at"),
        sa.PrimaryKeyConstraint("user_id", name="pk_alert_users"),
        sa.CheckConstraint("telegram_linked_via IN ('code', 'owner')", name="ck_alert_users_telegram_linked_via"),
        _fk("alert_users", "user_id", "users", "CASCADE"),
    )
    op.create_table(
        "alert_link_codes",
        sa.Column("id", sa.BigInteger()),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        _ts("created_at", nullable=False, default=True),
        _ts("expires_at", nullable=False),
        _ts("used_at"),
        sa.PrimaryKeyConstraint("id", name="pk_alert_link_codes"),
        sa.UniqueConstraint("user_id", name="uq_alert_link_codes_user_id"),
        sa.UniqueConstraint("code_hash", name="uq_alert_link_codes_code_hash"),
        _fk("alert_link_codes", "user_id", "users", "CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("alert_link_codes")
    op.drop_table("alert_users")
    op.drop_index("ix_alerts_account_id", table_name="alerts")
    op.drop_index("ix_alerts_user_id_created_at", table_name="alerts")
    op.drop_table("alerts")
    op.drop_index("ix_alert_state_account_id", table_name="alert_state")
    op.drop_table("alert_state")
    op.drop_index("ix_alert_rules_account_id", table_name="alert_rules")
    op.drop_table("alert_rules")
