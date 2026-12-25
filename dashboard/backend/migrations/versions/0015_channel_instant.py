"""per-account channel Instant entry switch

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-25

`po_account_channels.instant` (boolean, NOT NULL, default false): when true the bot places that channel's first
order on that account as soon as it sees the signal, instead of at the signal's entry time. Existing rows get false,
so nothing changes on upgrade. Downgrade drops the column (every switched-on Instant entry is lost; the bot then
waits for the entry time on every channel).
"""
import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("po_account_channels",
                  sa.Column("instant", sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("po_account_channels", "instant")
