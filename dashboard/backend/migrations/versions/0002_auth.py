"""auth: session token hash and stage, TOTP state, invites, recovery codes, login failures, audit ip/user agent

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = True, default: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     server_default=sa.func.now() if default else None)


def upgrade() -> None:
    op.add_column("users", _ts("totp_confirmed_at"))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger()))
    op.add_column("users", _ts("disabled_at"))

    # Sessions from before this revision have no token hash and can never be presented again.
    op.execute("DELETE FROM auth_sessions")
    op.add_column("auth_sessions", sa.Column("token_hash", sa.String(64), nullable=False))
    op.add_column("auth_sessions", sa.Column("stage", sa.String(8), nullable=False, server_default="full"))
    op.add_column("auth_sessions", _ts("last_2fa_at"))
    op.add_column("auth_sessions", sa.Column("ip", sa.String(64)))
    op.add_column("auth_sessions", sa.Column("user_agent", sa.String(400)))
    op.create_unique_constraint("uq_auth_sessions_token_hash", "auth_sessions", ["token_hash"])
    op.create_check_constraint(op.f("ck_auth_sessions_stage"), "auth_sessions", "stage IN ('mfa', 'enrol', 'full')")

    op.add_column("audit_log", sa.Column("ip", sa.String(64)))
    op.add_column("audit_log", sa.Column("user_agent", sa.String(400)))

    op.create_table(
        "invites",
        sa.Column("id", sa.BigInteger()),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("role", sa.String(16), nullable=False, server_default="user"),
        sa.Column("created_by", sa.BigInteger()),
        _ts("created_at", nullable=False, default=True),
        _ts("expires_at", nullable=False),
        _ts("used_at"),
        sa.Column("used_by", sa.BigInteger()),
        _ts("revoked_at"),
        sa.PrimaryKeyConstraint("id", name="pk_invites"),
        sa.UniqueConstraint("token_hash", name="uq_invites_token_hash"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_invites_created_by_users", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["used_by"], ["users.id"], name="fk_invites_used_by_users", ondelete="SET NULL"),
        sa.CheckConstraint("role IN ('owner', 'user')", name=op.f("ck_invites_role")),
    )
    op.create_table(
        "recovery_codes",
        sa.Column("id", sa.BigInteger()),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        _ts("created_at", nullable=False, default=True),
        _ts("used_at"),
        sa.PrimaryKeyConstraint("id", name="pk_recovery_codes"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_recovery_codes_user_id_users", ondelete="CASCADE"),
    )
    op.create_index("ix_recovery_codes_user_id", "recovery_codes", ["user_id"])
    op.create_table(
        "login_failures",
        sa.Column("id", sa.BigInteger()),
        sa.Column("email_hash", sa.String(64), nullable=False),
        sa.Column("ip", sa.String(64), nullable=False),
        _ts("at", nullable=False, default=True),
        sa.PrimaryKeyConstraint("id", name="pk_login_failures"),
    )
    op.create_index("ix_login_failures_email_hash_at", "login_failures", ["email_hash", "at"])
    op.create_index("ix_login_failures_ip_at", "login_failures", ["ip", "at"])


def downgrade() -> None:
    op.drop_table("login_failures")
    op.drop_table("recovery_codes")
    op.drop_table("invites")
    op.drop_column("audit_log", "user_agent")
    op.drop_column("audit_log", "ip")
    op.drop_constraint(op.f("ck_auth_sessions_stage"), "auth_sessions", type_="check")
    op.drop_constraint("uq_auth_sessions_token_hash", "auth_sessions", type_="unique")
    for col in ("user_agent", "ip", "last_2fa_at", "stage", "token_hash"):
        op.drop_column("auth_sessions", col)
    for col in ("disabled_at", "totp_last_step", "totp_confirmed_at"):
        op.drop_column("users", col)
