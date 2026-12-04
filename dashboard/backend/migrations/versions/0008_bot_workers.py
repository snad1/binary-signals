"""supervisor_tokens, worker_tokens, bot_status daily figures: one worker per account (Epic 8 phase B)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-04

Two new tables and two nullable columns; no existing row changes. `supervisor_tokens` holds the SHA-256 of the
po-demo supervisor's token, `worker_tokens` the SHA-256 of the current worker token per account (deleted with the
account). `bot_status.daily_pnl` and `daily_stop` carry today's realised P&L and which daily limit, if any, stopped
new ladders. Downgrade drops both tables (the supervisor and its workers lose access) and the two columns.
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bot_status", sa.Column("daily_pnl", sa.Double()))
    op.add_column("bot_status", sa.Column("daily_stop", sa.String(16)))
    op.create_table(
        "supervisor_tokens",
        sa.Column("id", sa.BigInteger()),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name="pk_supervisor_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_supervisor_tokens_token_hash"),
    )
    op.create_table(
        "worker_tokens",
        sa.Column("id", sa.BigInteger()),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name="pk_worker_tokens"),
        sa.UniqueConstraint("account_id", name="uq_worker_tokens_account_id"),
        sa.UniqueConstraint("token_hash", name="uq_worker_tokens_token_hash"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_worker_tokens_account_id_po_accounts",
                                ondelete="CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("worker_tokens")
    op.drop_table("supervisor_tokens")
    op.drop_column("bot_status", "daily_stop")
    op.drop_column("bot_status", "daily_pnl")
