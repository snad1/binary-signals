"""real-money opt-in per REAL account

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-23

New table `real_trading` (one row per REAL account that was ever opted in): the owner's opt-in switch (off by
default), the opt-in counter, who switched it and when. New nullable JSONB column `bot_status.real` for the real
worker's report. Nothing existing changes: no row means real trading is off.
Downgrade drops both (every opt-in is lost, so the bot can no longer run any real account).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "real_trading",
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("opt_in_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("opted_in_at", sa.DateTime(timezone=True)),
        sa.Column("opted_in_by", sa.BigInteger()),
        sa.Column("off_at", sa.DateTime(timezone=True)),
        sa.Column("off_reason", sa.String(32)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.BigInteger()),
        sa.PrimaryKeyConstraint("account_id", name="pk_real_trading"),
        sa.CheckConstraint("opt_in_id >= 0", name="ck_real_trading_opt_in_id"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_real_trading_account_id_po_accounts",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["opted_in_by"], ["users.id"], name="fk_real_trading_opted_in_by_users",
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], name="fk_real_trading_updated_by_users",
                                ondelete="SET NULL"),
    )
    op.add_column("bot_status", sa.Column("real", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("bot_status", "real")
    op.drop_table("real_trading")
