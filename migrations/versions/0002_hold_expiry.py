"""hold expiry: transfers.expires_at plus a sweep index

Revision ID: 0002_hold_expiry
Revises: fc01e9af40dd
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_hold_expiry"
down_revision = "fc01e9af40dd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transfers", sa.Column("expires_at", sa.DateTime(), nullable=True))
    op.create_index("ix_transfers_status_expires", "transfers", ["status", "expires_at"])


def downgrade() -> None:
    op.drop_index("ix_transfers_status_expires", table_name="transfers")
    op.drop_column("transfers", "expires_at")
