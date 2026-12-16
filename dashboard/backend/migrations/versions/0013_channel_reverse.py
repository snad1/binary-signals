"""per-account channel Reverse switch

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-16

`po_account_channels.reverse` (boolean, NOT NULL, default false): when true the demo bot trades that channel's
signals in the opposite direction on that account. Existing rows get false, so nothing changes on upgrade.
Downgrade drops the column (any switched-on Reverse is lost; the bot then trades every channel as posted).
"""
import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("po_account_channels",
                  sa.Column("reverse", sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("po_account_channels", "reverse")
