"""Integrity guards: status and amount CHECKs, cached balances, reversals,
append-only triggers on entries and audit_log.

Revision ID: 0005_integrity
Revises: 0004_auth_rbac
"""
from alembic import op
import sqlalchemy as sa

from app.integrity import create_append_only_triggers, drop_append_only_triggers

revision = "0005_integrity"
down_revision = "0004_auth_rbac"
branch_labels = None
depends_on = None

MAX_AMOUNT = 1_000_000_000_000  # Rs 10 billion in paise: a typo guard, not a limit
STATUSES = ("posted", "held", "captured", "released", "voided", "expired", "reversed")


def upgrade() -> None:
    op.add_column("accounts", sa.Column("cached_balance_minor", sa.Integer(),
                                        nullable=False, server_default="0"))
    # Backfill from the entries: the ledger stays the source of truth, this
    # column is only a cache that reconciliation compares against.
    op.execute(
        "UPDATE accounts SET cached_balance_minor = COALESCE("
        "(SELECT SUM(amount) FROM entries WHERE entries.account_id = accounts.id), 0)"
    )

    op.add_column("transfers", sa.Column("reverses_transfer_id", sa.String(32), nullable=True))
    op.create_index("uq_transfers_reverses", "transfers", ["reverses_transfer_id"],
                    unique=True)

    status_list = ", ".join(f"'{s}'" for s in STATUSES)
    with op.batch_alter_table("transfers") as b:
        b.create_check_constraint("ck_transfers_status_valid",
                                  f"status IN ({status_list})")
        b.create_check_constraint("ck_transfers_amount_max", f"amount <= {MAX_AMOUNT}")

    conn = op.get_bind()
    create_append_only_triggers(conn)


def downgrade() -> None:
    conn = op.get_bind()
    drop_append_only_triggers(conn)
    with op.batch_alter_table("transfers") as b:
        b.drop_constraint("ck_transfers_status_valid", type_="check")
        b.drop_constraint("ck_transfers_amount_max", type_="check")
    op.drop_index("uq_transfers_reverses", table_name="transfers")
    op.drop_column("transfers", "reverses_transfer_id")
    op.drop_column("accounts", "cached_balance_minor")
