"""recorder_tokens: the signal recorder reads its channel list from the dashboard (Epic 9)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-04

One new table; no existing row changes. It holds the SHA-256 of the recorder's token, which may only read the
channel list (GET /internal/recorder/channels). Downgrade drops it: a recorder in dashboard mode then gets 401 and
keeps running on its cached list or config.yaml.
"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "recorder_tokens",
        sa.Column("id", sa.BigInteger()),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name="pk_recorder_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_recorder_tokens_token_hash"),
    )


def downgrade() -> None:
    op.drop_table("recorder_tokens")
