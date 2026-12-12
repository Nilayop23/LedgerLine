"""one system account per (name, currency)

Duplicate HOLD clearing accounts can exist from before this constraint: merge
them first (entries are repointed, nothing is deleted except the empty duplicate
account row), then enforce uniqueness with a partial index so customer accounts
may still share a name.

Revision ID: 0003_unique_system_accounts
Revises: 0002_hold_expiry
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_unique_system_accounts"
down_revision = "0002_hold_expiry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT id, name, currency FROM accounts WHERE is_system"
    )).fetchall()
    groups: dict[tuple, list[str]] = {}
    for row in rows:
        groups.setdefault((row[1], row[2]), []).append(row[0])
    merged = 0
    for _key, ids in groups.items():
        if len(ids) < 2:
            continue
        keep, drop = sorted(ids)[0], sorted(ids)[1:]
        for dup in drop:
            bind.execute(sa.text("UPDATE entries SET account_id = :keep WHERE account_id = :dup"),
                         {"keep": keep, "dup": dup})
            bind.execute(sa.text("DELETE FROM accounts WHERE id = :dup"), {"dup": dup})
            merged += 1
    if merged:
        print(f"merged {merged} duplicate system account(s)")

    op.create_index(
        "uq_accounts_system_name_currency", "accounts", ["name", "currency"],
        unique=True,
        sqlite_where=sa.text("is_system = 1"),
        postgresql_where=sa.text("is_system"),
    )


def downgrade() -> None:
    op.drop_index("uq_accounts_system_name_currency", table_name="accounts")
