"""po accounts: session fingerprint and age, last connection test result

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

COLUMNS = (
    ("session_fingerprint", sa.String(64)),
    ("session_updated_at", sa.DateTime(timezone=True)),
    ("last_test_at", sa.DateTime(timezone=True)),
    ("last_test_ok", sa.Boolean()),
    ("last_test_balance", sa.Double()),
    ("last_test_is_demo", sa.Boolean()),
    ("last_test_error", sa.String(300)),
)


def upgrade() -> None:
    for name, type_ in COLUMNS:
        op.add_column("po_accounts", sa.Column(name, type_))


def downgrade() -> None:
    for name, _ in reversed(COLUMNS):
        op.drop_column("po_accounts", name)
