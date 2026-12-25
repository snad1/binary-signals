"""stats epochs (Start fresh stats)

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-25

New table `stats_epochs`: one row per "Start fresh stats" (the time it started, an optional label, who started it,
and when and by whom it was undone). `account_id` NULL is an all-accounts fresh start. Trade data is never touched:
an epoch only moves where the default figures start. No foreign key on `account_id`, because the legacy account
(PO_DEMO_LEGACY_ACCOUNT_ID) may have no row in `po_accounts`. Downgrade drops the table (every fresh start is
forgotten, so every figure counts from the first ladder again).
"""
import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "stats_epochs",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.BigInteger()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("label", sa.String(80)),
        sa.Column("created_by", sa.BigInteger()),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.Column("removed_by", sa.BigInteger()),
        sa.PrimaryKeyConstraint("id", name="pk_stats_epochs"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_stats_epochs_created_by_users",
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["removed_by"], ["users.id"], name="fk_stats_epochs_removed_by_users",
                                ondelete="SET NULL"),
    )
    op.create_index("ix_stats_epochs_account_id", "stats_epochs", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_stats_epochs_account_id", table_name="stats_epochs")
    op.drop_table("stats_epochs")
