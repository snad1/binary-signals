"""ladder_controls: per-ladder requests from the Live page (cancel, finish this level then stop, continue)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-04

A new table only; no existing table or row changes. Rows are only appended: the newest row of a ladder is what the
user wants for it, older rows are the history. The bot pulls the wanted state with its config (dashboard mode) and
reports the newest version it applied, which sets `applied_at`. `ladder_id` is the id in the bot's own po_demo.db
of that account (no foreign key: the ladder lives in SQLite). Downgrade drops the table with its history.
"""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ladder_controls",
        sa.Column("id", sa.BigInteger()),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("ladder_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("created_by", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("step_up_at", sa.DateTime(timezone=True)),
        sa.Column("applied_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name="pk_ladder_controls"),
        sa.UniqueConstraint("account_id", "version", name="uq_ladder_controls_account_id"),
        sa.CheckConstraint("action IN ('cancel', 'stop_after_level', 'continue')", name="ck_ladder_controls_action"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_ladder_controls_account_id_po_accounts",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_ladder_controls_created_by_users",
                                ondelete="SET NULL"),
    )
    op.create_index("ix_ladder_controls_account_ladder", "ladder_controls", ["account_id", "ladder_id"])


def downgrade() -> None:
    op.drop_index("ix_ladder_controls_account_ladder", table_name="ladder_controls")
    op.drop_table("ladder_controls")
