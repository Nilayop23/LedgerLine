"""The schema comes from Alembic; the app runs it at startup."""
from sqlalchemy import create_engine, inspect


def test_migrations_build_the_schema_and_are_idempotent(tmp_path):
    from app.migrate import run_migrations

    url = f"sqlite:///{tmp_path / 'migrated.db'}"
    run_migrations(url)
    run_migrations(url)  # second run is a no-op, not an error

    insp = inspect(create_engine(url))
    tables = set(insp.get_table_names())
    assert {"accounts", "transfers", "entries", "idempotency_keys", "audit_log",
            "users", "refresh_tokens", "api_keys"} <= tables
    assert "alembic_version" in tables
    transfer_cols = {c["name"] for c in insp.get_columns("transfers")}
    assert "expires_at" in transfer_cols
    assert "owner_id" in {c["name"] for c in insp.get_columns("accounts")}
    audit_cols = {c["name"] for c in insp.get_columns("audit_log")}
    assert {"actor_id", "auth_method", "request_id", "hash_version"} <= audit_cols
    # the idempotency key is scoped per principal now
    idem_pk = insp.get_pk_constraint("idempotency_keys")["constrained_columns"]
    assert set(idem_pk) == {"principal_id", "key"}


def test_upgrade_preserves_existing_data_and_backfills_the_cache(tmp_path):
    """The 0005 migration adds columns to tables that already hold money.

    Run to 0004, put real rows in, then upgrade to head: nothing lost, and the
    new cached balance is backfilled from the entries.
    """
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from app.migrate import ROOT

    url = f"sqlite:///{tmp_path / 'upgrade.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)

    command.upgrade(cfg, "0004_auth_rbac")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO accounts (id, name, currency, is_system, created_at) VALUES "
            "('a1', 'Mint', 'INR', 1, '2026-01-01 00:00:00'), "
            "('a2', 'Alice', 'INR', 0, '2026-01-01 00:00:00')"))
        conn.execute(text(
            "INSERT INTO transfers (id, idempotency_key, from_account_id, to_account_id, amount, "
            "status, description, created_at) VALUES "
            "('t1', 'k1', 'a1', 'a2', 5000, 'posted', '', '2026-01-01 00:00:00')"))
        conn.execute(text(
            "INSERT INTO entries (id, transfer_id, account_id, amount, created_at) VALUES "
            "('e1', 't1', 'a1', -5000, '2026-01-01 00:00:00'), "
            "('e2', 't1', 'a2', 5000, '2026-01-01 00:00:00')"))

    command.upgrade(cfg, "head")

    insp = inspect(engine)
    assert "cached_balance_minor" in {c["name"] for c in insp.get_columns("accounts")}
    assert "reverses_transfer_id" in {c["name"] for c in insp.get_columns("transfers")}
    with engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM entries")).scalar_one() == 2
        assert conn.execute(text("SELECT count(*) FROM transfers")).scalar_one() == 1
        balances = dict(conn.execute(text(
            "SELECT id, cached_balance_minor FROM accounts")).all())
    assert balances == {"a1": -5000, "a2": 5000}
