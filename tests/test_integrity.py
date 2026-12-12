"""Phase 3: the guards that stop the ledger from lying.

CHECK constraints, append-only tables, reversal by compensating entries,
partial capture, and reconciliation that actually catches a corrupted balance.
"""
import os
import tempfile

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import ledger
from app.models import MAX_AMOUNT, Account, Entry, Transfer

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp}/integrity-tests.db")


@pytest.fixture()
def db():
    from app.db import Base, SessionLocal, engine
    from app.integrity import create_append_only_triggers

    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        create_append_only_triggers(conn)
    session = SessionLocal()
    yield session
    session.close()


def _accounts(db):
    mint = Account(name="Mint", is_system=True)
    alice = Account(name="Alice")
    bob = Account(name="Bob")
    db.add_all([mint, alice, bob])
    db.commit()
    ledger.post_transfer(db, mint.id, alice.id, 100_000, "seed-fund", "Opening balance")
    return mint, alice, bob


def test_amounts_must_be_positive_and_below_the_cap(db):
    mint, alice, _bob = _accounts(db)
    with pytest.raises(ledger.LedgerError):
        ledger.post_transfer(db, mint.id, alice.id, 0, "zero")
    with pytest.raises(ledger.LedgerError):
        ledger.post_transfer(db, mint.id, alice.id, MAX_AMOUNT + 1, "too-big")


def test_database_rejects_an_unknown_status(db):
    mint, alice, _bob = _accounts(db)
    with pytest.raises(IntegrityError):
        db.execute(text(
            "INSERT INTO transfers (id, idempotency_key, from_account_id, to_account_id, "
            "amount, status, description, created_at) VALUES "
            "('bad1', 'bad1', :a, :b, 100, 'refunded', '', '2026-01-01 00:00:00')"),
            {"a": mint.id, "b": alice.id})
    db.rollback()


def test_entries_and_audit_rows_cannot_be_updated_or_deleted(db):
    _mint, alice, _bob = _accounts(db)
    with pytest.raises(Exception) as excinfo:
        db.execute(text("UPDATE entries SET amount = amount + 1 WHERE account_id = :a"),
                   {"a": alice.id})
    db.rollback()
    assert "append-only" in str(excinfo.value)

    with pytest.raises(Exception) as excinfo:
        db.execute(text("DELETE FROM entries"))
    db.rollback()
    assert "append-only" in str(excinfo.value)

    with pytest.raises(Exception) as excinfo:
        db.execute(text("UPDATE audit_log SET payload = '{}'"))
    db.rollback()
    assert "append-only" in str(excinfo.value)


def test_reversal_compensates_and_happens_once(db):
    _mint, alice, bob = _accounts(db)
    original = ledger.post_transfer(db, alice.id, bob.id, 25_000, "pay-1", "Rent")
    assert ledger.get_balance(db, alice.id) == 75_000
    assert ledger.get_balance(db, bob.id) == 25_000

    reversal = ledger.reverse(db, original.id, "rev-1")
    assert reversal.from_account_id == bob.id and reversal.to_account_id == alice.id
    assert reversal.reverses_transfer_id == original.id
    assert ledger.get_balance(db, alice.id) == 100_000
    assert ledger.get_balance(db, bob.id) == 0
    # nothing was deleted: the original and the reversal both exist
    assert db.query(Transfer).filter(Transfer.id == original.id).count() == 1
    assert db.query(Entry).filter(Entry.transfer_id == original.id).count() == 2

    with pytest.raises(ledger.ReversalConflict):
        ledger.reverse(db, original.id, "rev-2")
    # the same key replays instead of reversing twice
    again = ledger.reverse(db, original.id, "rev-1")
    assert again.id == reversal.id
    assert ledger.verify_audit_chain(db) is True


def test_a_reversal_cannot_itself_be_reversed(db):
    _mint, alice, bob = _accounts(db)
    original = ledger.post_transfer(db, alice.id, bob.id, 1_000, "pay-2")
    reversal = ledger.reverse(db, original.id, "rev-3")
    with pytest.raises(ledger.ReversalConflict):
        ledger.reverse(db, reversal.id, "rev-4")


def test_partial_capture_releases_the_remainder(db):
    _mint, alice, bob = _accounts(db)
    hold = ledger.hold(db, alice.id, bob.id, 40_000, "hold-1", "Hotel")
    captured = ledger.capture(db, hold.id, 30_000, "cap-1")
    assert captured.status == "captured" and captured.amount == 30_000
    assert ledger.get_balance(db, alice.id) == 100_000 - 30_000
    assert ledger.get_balance(db, bob.id) == 30_000
    # the 10,000 not captured is back with Alice, nothing stuck in HOLD
    held = db.execute(text("SELECT COALESCE(SUM(amount), 0) FROM entries e "
                           "JOIN accounts a ON a.id = e.account_id "
                           "WHERE a.name LIKE 'HOLD:%'")).scalar_one()
    assert int(held) == 0


def test_reconcile_is_clean_after_real_work_and_catches_a_corrupted_cache(db):
    _mint, alice, bob = _accounts(db)
    ledger.post_transfer(db, alice.id, bob.id, 5_000, "pay-3")
    hold = ledger.hold(db, alice.id, bob.id, 2_000, "hold-2")
    ledger.capture(db, hold.id, 1_500, "cap-2")

    clean = ledger.reconcile(db)
    assert clean["ok"] is True, clean
    assert clean["cached_balance_mismatches"] == []
    assert all(clean["invariants"].values()), clean["invariants"]

    # corrupt the cache the way a bad migration or a manual fix would
    db.execute(text("UPDATE accounts SET cached_balance_minor = cached_balance_minor + 7 "
                    "WHERE id = :a"), {"a": bob.id})
    db.commit()

    dirty = ledger.reconcile(db)
    assert dirty["ok"] is False
    assert dirty["invariants"]["cached_balances_match_entries"] is False
    assert [m["account_id"] for m in dirty["cached_balance_mismatches"]] == [bob.id]
    assert dirty["cached_balance_mismatches"][0]["cached"] - dirty["cached_balance_mismatches"][0]["computed"] == 7
