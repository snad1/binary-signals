"""initial schema: users, auth_sessions, po_accounts, channels, settings, audit_log

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _ts(name: str, default: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False,
                     server_default=sa.func.now() if default else None)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger()),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False, server_default="user"),
        sa.Column("totp_secret_enc", sa.LargeBinary()),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint("role IN ('owner', 'user')", name="ck_users_role"),
    )
    op.create_table(
        "auth_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        _ts("created_at"),
        _ts("last_seen_at"),
        _ts("expires_at", default=False),
        _ts("absolute_expires_at", default=False),
        sa.PrimaryKeyConstraint("id", name="pk_auth_sessions"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_auth_sessions_user_id_users", ondelete="CASCADE"),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_table(
        "po_accounts",
        sa.Column("id", sa.BigInteger()),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False, server_default="demo"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("session_enc", sa.LargeBinary()),
        sa.Column("endpoints", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_po_accounts"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_po_accounts_user_id_users", ondelete="CASCADE"),
        sa.CheckConstraint("kind IN ('demo', 'real')", name="ck_po_accounts_kind"),
    )
    op.create_index("ix_po_accounts_user_id", "po_accounts", ["user_id"])
    op.create_table(
        "channels",
        sa.Column("id", sa.BigInteger()),
        sa.Column("chat_id", sa.String(64), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("tz", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("format", sa.String(64)),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.PrimaryKeyConstraint("id", name="pk_channels"),
        sa.UniqueConstraint("chat_id", name="uq_channels_chat_id"),
    )
    op.create_table(
        "settings",
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("account_id", "key", name="pk_settings"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_settings_account_id_po_accounts",
                                ondelete="CASCADE"),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger()),
        sa.Column("user_id", sa.BigInteger()),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("detail", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        _ts("at"),
        sa.PrimaryKeyConstraint("id", name="pk_audit_log"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_audit_log_user_id_users", ondelete="SET NULL"),
    )
    op.create_index("ix_audit_log_user_id", "audit_log", ["user_id"])
    op.create_index("ix_audit_log_at", "audit_log", ["at"])


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("settings")
    op.drop_table("channels")
    op.drop_table("po_accounts")
    op.drop_table("auth_sessions")
    op.drop_table("users")
