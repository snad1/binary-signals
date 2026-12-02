"""bot_controls: desired pause / resume / stop / clear-HALT state per PO account, with history

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02

A new table only; no existing row changes. Accounts without a row are "running normally". The dashboard only
appends rows; the bot reads the newest one from Epic 8 on and sets applied_at. Downgrade drops the table with its
whole history.
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bot_controls",
        sa.Column("id", sa.BigInteger()),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("new_ladders", sa.String(16), nullable=False, server_default="allowed"),
        sa.Column("stop_after_current", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("halt_clear_requested_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("applied_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name="pk_bot_controls"),
        sa.UniqueConstraint("account_id", "version", name="uq_bot_controls_account_id"),
        sa.CheckConstraint("action IN ('pause', 'resume', 'stop_after_current', 'clear_halt')",
                           name="ck_bot_controls_action"),
        sa.CheckConstraint("new_ladders IN ('allowed', 'paused')", name="ck_bot_controls_new_ladders"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_bot_controls_account_id_po_accounts",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_bot_controls_created_by_users",
                                ondelete="SET NULL"),
    )


def downgrade() -> None:
    op.drop_table("bot_controls")
