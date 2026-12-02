"""channels: Telethon peer, parser fields, status, nudge, samples, per-account trading

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-02

Drops `channels.enabled` (never used; `status` replaces it) and makes `chat_id` nullable (a @username channel has no
numeric id until the owner adds one). Downgrade puts `enabled` back as status = 'recording' and deletes channels
without a numeric id, because 0003's `chat_id` is NOT NULL.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _new_columns() -> tuple[sa.Column, ...]:
    """Fresh Column objects each call: alembic attaches them to a table, so they cannot be reused."""
    return (
        sa.Column("peer", sa.String(64)),
        sa.Column("templates", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("expiry_s", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("max_mg", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("unmarked_otc", sa.String(8), nullable=False, server_default="never"),
        sa.Column("incoming_only", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.String(16), nullable=False, server_default="onboarding"),
        sa.Column("nudge", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("ready_at", sa.DateTime(timezone=True)),
        sa.Column("ready_by", sa.BigInteger()),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
    )


CHECKS = (
    ("status", "status IN ('onboarding', 'recording', 'archived')"),
    ("format", "format IN ('generic', 'po_signal_bot', 'custom')"),
    ("unmarked_otc", "unmarked_otc IN ('never', 'weekend', 'always')"),
)


def upgrade() -> None:
    for col in _new_columns():
        op.add_column("channels", col)
    # rows from before 0004 (none are written by 0001-0003 code) keep their id as the peer and start onboarding
    op.execute("UPDATE channels SET peer = chat_id, format = COALESCE(NULLIF(format, ''), 'generic')")
    op.execute("UPDATE channels SET format = 'generic' WHERE format NOT IN ('generic', 'po_signal_bot', 'custom')")
    op.alter_column("channels", "peer", nullable=False)
    op.alter_column("channels", "chat_id", nullable=True)
    op.alter_column("channels", "format", nullable=False, server_default="generic")
    op.drop_column("channels", "enabled")
    op.create_unique_constraint("uq_channels_peer", "channels", ["peer"])
    op.create_foreign_key("fk_channels_ready_by_users", "channels", "users", ["ready_by"], ["id"],
                          ondelete="SET NULL")
    for name, cond in CHECKS:
        op.create_check_constraint(f"ck_channels_{name}", "channels", cond)

    op.create_table(
        "channel_samples",
        sa.Column("id", sa.BigInteger()),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.BigInteger()),
        sa.PrimaryKeyConstraint("id", name="pk_channel_samples"),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"], name="fk_channel_samples_channel_id_channels",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_channel_samples_created_by_users",
                                ondelete="SET NULL"),
    )
    op.create_index("ix_channel_samples_channel_id", "channel_samples", ["channel_id"])
    op.create_table(
        "po_account_channels",
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("account_id", "channel_id", name="pk_po_account_channels"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"],
                                name="fk_po_account_channels_account_id_po_accounts", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"], name="fk_po_account_channels_channel_id_channels",
                                ondelete="CASCADE"),
    )
    op.create_index("ix_po_account_channels_channel_id", "po_account_channels", ["channel_id"])


def downgrade() -> None:
    op.drop_table("po_account_channels")
    op.drop_table("channel_samples")
    op.add_column("channels", sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.execute("UPDATE channels SET enabled = (status = 'recording')")
    op.execute("DELETE FROM channels WHERE chat_id IS NULL")
    for name, _ in CHECKS:
        op.drop_constraint(f"ck_channels_{name}", "channels", type_="check")
    op.drop_constraint("fk_channels_ready_by_users", "channels", type_="foreignkey")
    op.drop_constraint("uq_channels_peer", "channels", type_="unique")
    op.alter_column("channels", "format", nullable=True, server_default=None)
    op.alter_column("channels", "chat_id", nullable=False)
    for col in reversed(_new_columns()):
        op.drop_column("channels", col.name)
