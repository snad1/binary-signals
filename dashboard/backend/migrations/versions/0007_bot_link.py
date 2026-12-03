"""bot_tokens, bot_status, bot_controls.step_up_at: the demo bot reads the dashboard (Epic 8 phase A)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03

Two new tables and one nullable column; no existing row changes. `bot_tokens` holds the SHA-256 of each account's
bot token (one per account), `bot_status` the newest status report per account. `bot_controls.step_up_at` records
when a control request was confirmed with 2FA; rows from before stay NULL, so an old clear-HALT request can never
clear a HALT. Downgrade drops both tables (every bot token stops working) and the column.
"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bot_controls", sa.Column("step_up_at", sa.DateTime(timezone=True)))
    op.create_table(
        "bot_tokens",
        sa.Column("id", sa.BigInteger()),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name="pk_bot_tokens"),
        sa.UniqueConstraint("account_id", name="uq_bot_tokens_account_id"),
        sa.UniqueConstraint("token_hash", name="uq_bot_tokens_token_hash"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_bot_tokens_account_id_po_accounts",
                                ondelete="CASCADE"),
    )
    op.create_table(
        "bot_status",
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_utc", sa.Double()),
        sa.Column("connected", sa.Boolean(), nullable=False),
        sa.Column("demo_verified", sa.Boolean(), nullable=False),
        sa.Column("balance", sa.Double()),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("halted", sa.Boolean(), nullable=False),
        sa.Column("halt_reason", sa.String(300)),
        sa.Column("applied_version", sa.String(64)),
        sa.Column("applied_money_version", sa.Integer()),
        sa.Column("applied_control_version", sa.Integer()),
        sa.Column("running", sa.Integer()),
        sa.Column("scheduled", sa.Integer()),
        sa.Column("note", sa.String(300)),
        sa.Column("bot_version", sa.String(32)),
        sa.Column("mismatch_since", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("account_id", name="pk_bot_status"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_bot_status_account_id_po_accounts",
                                ondelete="CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("bot_status")
    op.drop_table("bot_tokens")
    op.drop_column("bot_controls", "step_up_at")
