"""users, refresh token families, api keys, account ownership, audit actor

Additive only: existing rows keep working. Accounts get a nullable owner (system
accounts stay unowned), audit rows get actor columns with hash_version 1 (the
old hash formula) so the chain still verifies, and idempotency keys become
scoped per principal - which needs a primary key change, so that one table is
rebuilt and its rows copied across.

Revision ID: 0004_auth_rbac
Revises: 0003_unique_system_accounts
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_auth_rbac"
down_revision = "0003_unique_system_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("email", sa.String(200), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(20), nullable=False, server_default="customer"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("failed_logins", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(), nullable=True),
        sa.Column("last_login_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("family_id", sa.String(32), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("replaced_by", sa.String(32), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("user_agent", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])
    op.create_index("ix_refresh_tokens_family", "refresh_tokens", ["family_id"])
    op.create_index("ix_refresh_tokens_token_hash", "refresh_tokens", ["token_hash"], unique=True)

    op.create_table(
        "api_keys",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False, server_default=""),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("scopes", sa.String(120), nullable=False, server_default="read"),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])
    op.create_index("ix_api_keys_prefix", "api_keys", ["prefix"])

    # Plain ADD COLUMN on both engines: no table rebuild, so the partial unique
    # index on system accounts from 0003 survives untouched. SQLite cannot add
    # a foreign key to an existing table without rebuilding it, so the FK is
    # created only where the engine supports it; SQLite does not enforce FKs by
    # default anyway, and the app never writes an unknown owner id.
    op.add_column("accounts", sa.Column("owner_id", sa.String(32), nullable=True))
    op.create_index("ix_accounts_owner_id", "accounts", ["owner_id"])
    if op.get_bind().dialect.name != "sqlite":
        op.create_foreign_key("fk_accounts_owner_id_users", "accounts", "users",
                              ["owner_id"], ["id"])

    op.add_column("audit_log", sa.Column("actor_id", sa.String(32), nullable=True))
    op.add_column("audit_log", sa.Column("actor_role", sa.String(20), nullable=True))
    op.add_column("audit_log", sa.Column("auth_method", sa.String(20), nullable=False,
                                         server_default="system"))
    op.add_column("audit_log", sa.Column("request_id", sa.String(64), nullable=True))
    op.add_column("audit_log", sa.Column("hash_version", sa.Integer(), nullable=False,
                                         server_default="1"))

    # The same key must now be usable by two different principals, so the
    # global unique index on transfers.idempotency_key becomes a plain index.
    # Uniqueness is enforced by idempotency_keys (principal_id, key) below.
    op.drop_index("ix_transfers_idempotency_key", table_name="transfers")
    op.create_index("ix_transfers_idempotency_key", "transfers", ["idempotency_key"], unique=False)

    # Idempotency keys: primary key becomes (principal_id, key).
    op.create_table(
        "idempotency_keys_v2",
        sa.Column("principal_id", sa.String(40), primary_key=True, nullable=False),
        sa.Column("key", sa.String(160), primary_key=True, nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("transfer_id", sa.String(32), sa.ForeignKey("transfers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.execute(
        "INSERT INTO idempotency_keys_v2 (principal_id, key, request_hash, transfer_id, created_at) "
        "SELECT 'system', key, request_hash, transfer_id, created_at FROM idempotency_keys"
    )
    op.drop_table("idempotency_keys")
    op.rename_table("idempotency_keys_v2", "idempotency_keys")


def downgrade() -> None:
    op.drop_index("ix_transfers_idempotency_key", table_name="transfers")
    op.create_index("ix_transfers_idempotency_key", "transfers", ["idempotency_key"], unique=True)
    op.create_table(
        "idempotency_keys_v1",
        sa.Column("key", sa.String(160), primary_key=True, nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("transfer_id", sa.String(32), sa.ForeignKey("transfers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.execute(
        "INSERT INTO idempotency_keys_v1 (key, request_hash, transfer_id, created_at) "
        "SELECT key, request_hash, transfer_id, created_at FROM idempotency_keys"
    )
    op.drop_table("idempotency_keys")
    op.rename_table("idempotency_keys_v1", "idempotency_keys")

    with op.batch_alter_table("audit_log") as b:
        for col in ("actor_id", "actor_role", "auth_method", "request_id", "hash_version"):
            b.drop_column(col)
    op.drop_index("ix_accounts_owner_id", table_name="accounts")
    with op.batch_alter_table("accounts") as b:
        b.drop_column("owner_id")
    op.drop_table("api_keys")
    op.drop_table("refresh_tokens")
    op.drop_table("users")
