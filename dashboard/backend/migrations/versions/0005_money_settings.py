"""money_settings: versioned money and Martingale settings per PO account

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02

A new table only; no existing row changes. Accounts without a row use the defaults (today's live demo config).
Downgrade drops the table and with it every saved version.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "money_settings",
        sa.Column("id", sa.BigInteger()),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.Column("changed", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("source", sa.String(16), nullable=False, server_default="dashboard"),
        sa.Column("created_by", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_money_settings"),
        sa.UniqueConstraint("account_id", "version", name="uq_money_settings_account_id"),
        sa.CheckConstraint("source IN ('dashboard', 'import')", name="ck_money_settings_source"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"], name="fk_money_settings_account_id_po_accounts",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_money_settings_created_by_users",
                                ondelete="SET NULL"),
    )


def downgrade() -> None:
    op.drop_table("money_settings")
