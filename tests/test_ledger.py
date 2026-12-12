"""Day 1 tests: double-entry conservation, funds checks, idempotency,
audit-chain integrity, and a threaded concurrency stress test."""
import os
import threading

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import ledger
from app.db import Base
from app.models import Account, AuditLog, Entry


@pytest.fixture()
def db():
    url = os.environ.get("DATABASE_URL")
    if url:  # run the same suite against real PostgreSQL
        engine = create_engine(url)
        Base.metadata.drop_all(engine)
    else:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                               poolclass=StaticPool)  # one shared in-memory DB across threads
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = Session()
    yield session
    session.close()


def make_account(db, name, is_system=0):
    a = Account(name=name, is_system=is_system)
    db.add(a)
    db.commit()
    return a


def fund(db, system, user, amount, key):
    return ledger.post_transfer(db, system.id, user.id, amount, key)


def test_double_entry_conservation(db):
    system = make_account(db, "mint", is_system=1)
    alice = make_account(db, "alice")
    bob = make_account(db, "bob")
    fund(db, system, alice, 10_000, "seed-1")
    ledger.post_transfer(db, alice.id, bob.id, 2_500, "t-1")

    assert ledger.get_balance(db, alice.id) == 7_500
    assert ledger.get_balance(db, bob.id) == 2_500
    # Global invariant: all entries sum to zero.
    total = db.execute(select(func.coalesce(func.sum(Entry.amount), 0))).scalar_one()
    assert total == 0


def test_insufficient_funds_rejected(db):
    system = make_account(db, "mint", is_system=1)
    alice = make_account(db, "alice")
    bob = make_account(db, "bob")
    fund(db, system, alice, 100, "seed-1")
    with pytest.raises(ledger.InsufficientFunds):
        ledger.post_transfer(db, alice.id, bob.id, 101, "t-1")
    # Failed transfer left no trace.
    assert db.execute(select(func.count(Entry.id))).scalar_one() == 2
    assert db.execute(select(func.count(AuditLog.seq))).scalar_one() == 1


def test_idempotent_retry_returns_same_transfer(db):
    system = make_account(db, "mint", is_system=1)
    alice = make_account(db, "alice")
    bob = make_account(db, "bob")
    fund(db, system, alice, 1_000, "seed-1")

    t1 = ledger.post_transfer(db, alice.id, bob.id, 400, "pay-1")
    t2 = ledger.post_transfer(db, alice.id, bob.id, 400, "pay-1")
    assert t1.id == t2.id
    assert ledger.get_balance(db, alice.id) == 600  # charged once, not twice


def test_idempotency_key_reuse_with_different_amount_conflicts(db):
    system = make_account(db, "mint", is_system=1)
    alice = make_account(db, "alice")
    bob = make_account(db, "bob")
    fund(db, system, alice, 1_000, "seed-1")
    ledger.post_transfer(db, alice.id, bob.id, 400, "pay-1")
    with pytest.raises(ledger.IdempotencyConflict):
        ledger.post_transfer(db, alice.id, bob.id, 401, "pay-1")


def test_audit_chain_detects_tampering(db):
    system = make_account(db, "mint", is_system=1)
    alice = make_account(db, "alice")
    bob = make_account(db, "bob")
    fund(db, system, alice, 1_000, "seed-1")
    ledger.post_transfer(db, alice.id, bob.id, 400, "t-1")
    assert ledger.verify_audit_chain(db) is True

    row = db.execute(select(AuditLog).order_by(AuditLog.seq)).scalars().first()
    row.payload = row.payload.replace("1000", "9999")  # attacker edits history
    db.commit()
    assert ledger.verify_audit_chain(db) is False


def test_parallel_transfers_never_overspend(db):
    """20 threads each try to spend 1 unit from a 10-unit account:
    exactly 10 must succeed, 10 must fail, final balance exactly 0."""
    system = make_account(db, "mint", is_system=1)
    alice = make_account(db, "alice")
    bob = make_account(db, "bob")
    fund(db, system, alice, 10, "seed-1")

    results, lock = [], threading.Lock()

    def spend(i):
        session = db.session_factory() if hasattr(db, "session_factory") else type(db)(bind=db.bind)
        try:
            ledger.post_transfer(session, alice.id, bob.id, 1, f"race-{i}")
            with lock:
                results.append("ok")
        except ledger.InsufficientFunds:
            with lock:
                results.append("rejected")
        finally:
            session.close()

    threads = [threading.Thread(target=spend, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count("ok") == 10
    assert results.count("rejected") == 10
    check = type(db)(bind=db.bind)
    assert ledger.get_balance(check, alice.id) == 0
    assert ledger.get_balance(check, bob.id) == 10
    check.close()
