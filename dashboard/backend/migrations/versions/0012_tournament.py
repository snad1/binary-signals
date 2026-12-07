"""tournament accounts: a third PO account kind, its tournament settings, and the tournament fields of bot_status

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-06

`po_accounts.kind` gains 'tournament' (the column widens from 8 to 16 characters; existing rows keep 'demo' or
'real'). New table `tournament_settings` (one row per tournament account: name, the tournament's id when known,
start balance, max stake per order). `bot_status` gets two nullable columns, `mode` (dry or live) and
`tournament_guard` (the guard's reason when it tripped); demo bots never send them, so their rows keep NULL.
Downgrade refuses while a tournament account exists (it would not fit the old check), then drops the table and
the columns and restores the old check and width.
"""
import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_po_accounts_kind", "po_accounts", type_="check")
    op.alter_column("po_accounts", "kind", type_=sa.String(16), existing_type=sa.String(8), existing_nullable=False,
                    existing_server_default="demo")
    op.create_check_constraint("ck_po_accounts_kind", "po_accounts", "kind IN ('demo', 'real', 'tournament')")
    op.create_table(
        "tournament_settings",
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("ref", sa.String(64)),
        sa.Column("start_balance", sa.Double(), nullable=False),
        sa.Column("max_stake", sa.Double(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.BigInteger()),
        sa.PrimaryKeyConstraint("account_id", name="pk_tournament_settings"),
        sa.CheckConstraint("start_balance > 0", name="ck_tournament_settings_start_balance"),
        sa.CheckConstraint("max_stake > 0", name="ck_tournament_settings_max_stake"),
        sa.ForeignKeyConstraint(["account_id"], ["po_accounts.id"],
                                name="fk_tournament_settings_account_id_po_accounts", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], name="fk_tournament_settings_updated_by_users",
                                ondelete="SET NULL"),
    )
    op.add_column("bot_status", sa.Column("mode", sa.String(8)))
    op.add_column("bot_status", sa.Column("tournament_guard", sa.String(300)))


def downgrade() -> None:
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM po_accounts WHERE kind = 'tournament'")).scalar()
    if n:
        raise RuntimeError(f"{n} tournament account(s) exist; delete them in the dashboard before downgrading")
    op.drop_column("bot_status", "tournament_guard")
    op.drop_column("bot_status", "mode")
    op.drop_table("tournament_settings")
    op.drop_constraint("ck_po_accounts_kind", "po_accounts", type_="check")
    op.alter_column("po_accounts", "kind", type_=sa.String(8), existing_type=sa.String(16), existing_nullable=False,
                    existing_server_default="demo")
    op.create_check_constraint("ck_po_accounts_kind", "po_accounts", "kind IN ('demo', 'real')")
