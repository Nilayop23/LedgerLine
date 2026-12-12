"""Database-level guards: append-only tables, and the demo's deliberate bypass.

Entries and audit rows are never updated or deleted. Triggers enforce that at
the database, so a bug in the application (or a stray psql session) cannot
rewrite history through the normal path.

An attacker with direct database access can drop a trigger, which is exactly
why the audit log is a hash chain rather than a table with a "do not edit"
comment. The /demo/tamper endpoint simulates that attacker: it drops the
trigger, edits a row and puts the trigger back, so the chain check has
something real to catch.
"""
from sqlalchemy import text
from sqlalchemy.orm import Session

APPEND_ONLY_TABLES = ("entries", "audit_log")

_PG_FN = """
CREATE OR REPLACE FUNCTION ledgerline_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'ledgerline: % is append-only (% blocked)', TG_TABLE_NAME, TG_OP;
END;
$$ LANGUAGE plpgsql;
"""


def trigger_name(table: str, op: str) -> str:
    return f"trg_{table}_{op.lower()}_append_only"


def create_append_only_triggers(conn) -> None:
    """Create the guards. Safe to call twice (IF NOT EXISTS / OR REPLACE)."""
    dialect = conn.dialect.name
    if dialect == "postgresql":
        conn.execute(text(_PG_FN))
        for table in APPEND_ONLY_TABLES:
            for op in ("UPDATE", "DELETE"):
                conn.execute(text(
                    f"DROP TRIGGER IF EXISTS {trigger_name(table, op)} ON {table}"))
                conn.execute(text(
                    f"CREATE TRIGGER {trigger_name(table, op)} BEFORE {op} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION ledgerline_append_only()"))
    else:
        for table in APPEND_ONLY_TABLES:
            for op in ("UPDATE", "DELETE"):
                conn.execute(text(
                    f"CREATE TRIGGER IF NOT EXISTS {trigger_name(table, op)} "
                    f"BEFORE {op} ON {table} "
                    f"BEGIN SELECT RAISE(ABORT, 'ledgerline: {table} is append-only'); END"))


def drop_append_only_triggers(conn) -> None:
    for table in APPEND_ONLY_TABLES:
        for op in ("UPDATE", "DELETE"):
            conn.execute(text(f"DROP TRIGGER IF EXISTS {trigger_name(table, op)}"))


def tamper_with_guards_off(db: Session, work) -> None:
    """Run `work` with the append-only guards temporarily removed (demo only).

    One transaction: drop the triggers, flush the edit, put them back, commit.
    Committing in the middle would end the transaction and hand the connection
    back, so the triggers would never come back.
    """
    conn = db.connection()
    drop_append_only_triggers(conn)
    try:
        work()
        db.flush()
    finally:
        create_append_only_triggers(conn)
    db.commit()
