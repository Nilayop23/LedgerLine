"""Concurrency scenarios: the same functions the Race lab calls, asserted.

Run against SQLite by default, or against PostgreSQL with DATABASE_URL set, so
the locking claims are checked on the database that actually has row locks.
"""
import os
import threading

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import ledger, scenarios
from app.db import Base
from app.models import Account, AuditLog, Entry, Transfer


@pytest.fixture()
def sf(tmp_path):
    """A session factory the scenarios can hand to threads.

    SQLite uses a real file, not an in-memory StaticPool: threads then get one
    connection each, exactly like production SQLite. Sharing a single sqlite3
    connection across threads makes unrelated statements interleave.
    """
    url = os.environ.get("DATABASE_URL")
    if url:
        engine = create_engine(url, pool_size=30, max_overflow=30)
        Base.metadata.drop_all(engine)
    else:
        db_path = tmp_path / "concurrency.db"
        engine = create_engine(f"sqlite:///{db_path}",
                               connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()


def _assert_passed(result):
    failed = [v for v in result["verdicts"] if not v["ok"]]
    assert not failed, failed
    assert result["passed"] is True


def test_overspend_scenario(sf):
    result = scenarios.run("overspend", sf, units=10)
    _assert_passed(result)
    assert result["counts"]["ok"] == 10
    assert result["counts"]["rejected"] == 10


def test_opposite_direction_transfers_do_not_deadlock(sf):
    result = scenarios.run("deadlock", sf, units=40)
    _assert_passed(result)
    assert result["counts"] == {"ok": 40, "rejected": 0, "error": 0}


def test_capture_and_void_race_settles_once(sf):
    result = scenarios.run("hold-race", sf, units=20)
    _assert_passed(result)
    assert result["counts"]["ok"] == 1, result["counts"]
    db = sf()
    try:
        settlements = db.execute(
            select(func.count(Transfer.id)).where(Transfer.hold_id.is_not(None))
        ).scalar_one()
        assert settlements == 1
    finally:
        db.close()


def test_fifty_callers_one_charge(sf):
    result = scenarios.run("same-key", sf, units=50)
    _assert_passed(result)
    assert result["counts"] == {"ok": 50, "rejected": 0, "error": 0}


def test_mixed_workload_keeps_invariants(sf):
    result = scenarios.run("mixed", sf, units=40)
    _assert_passed(result)
    inv = result["invariants"]
    assert inv["entries_sum_minor"] == 0
    assert inv["negative_balances"] == []
    assert inv["audit_chain_valid"] is True
    assert inv["transfers_without_two_legs"] == 0


def test_audit_chain_stays_linear_under_concurrent_writers(sf):
    """Regression: writers on different account pairs used to read the same
    audit tail and both chain onto it, forking the chain (chain_valid False)."""
    db = sf()
    mint = Account(name="Mint", is_system=True)
    db.add(mint)
    db.commit()
    people = []
    for i in range(4):
        acct = Account(name=f"p{i}")
        db.add(acct)
        db.commit()
        people.append(acct.id)
    for i, acct_id in enumerate(people):
        ledger.post_transfer(db, mint.id, acct_id, 100_000, f"seed-{i}")
    db.close()

    ids = people
    barrier = threading.Barrier(40)
    failures = []

    def work(i):
        session = sf()
        try:
            barrier.wait(timeout=20)
            src, dst = ids[i % 4], ids[(i + 1) % 4]
            ledger.post_transfer(session, src, dst, 100, f"chain-{i}")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{type(exc).__name__}: {exc}")
        finally:
            session.close()

    threads = [threading.Thread(target=work, args=(i,)) for i in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert failures == []
    db = sf()
    try:
        assert ledger.verify_audit_chain(db) is True
        prevs = db.execute(select(AuditLog.prev_hash)).scalars().all()
        assert len(prevs) == len(set(prevs)), "two audit rows chained onto the same parent"
    finally:
        db.close()


def test_second_capture_sees_committed_state(sf):
    """Regression: the hold row used to come back from the session identity map
    with a stale 'held' status, so two captures could settle one hold."""
    db1, db2 = sf(), sf()
    try:
        mint = Account(name="Mint", is_system=True)
        payer = Account(name="payer")
        payee = Account(name="payee")
        db1.add_all([mint, payer, payee])
        db1.commit()
        ledger.post_transfer(db1, mint.id, payer.id, 10_000, "fund")
        hold = ledger.hold(db1, payer.id, payee.id, 5_000, "hold-1")
        # db2 sees the hold while it is still held, then someone else settles it
        assert db2.get(Transfer, hold.id).status == "held"
        ledger.capture(db1, hold.id, 5_000, "cap-1")
        with pytest.raises(ledger.LedgerError):
            ledger.capture(db2, hold.id, 5_000, "cap-2")
        assert ledger.get_balance(db2, payee.id) == 5_000
    finally:
        db1.close()
        db2.close()


def test_hold_expiry_scenario(sf):
    result = scenarios.run("hold-expiry", sf, units=20)
    _assert_passed(result)
    captures = [u for u in result["units"] if u["kind"] == "capture"]
    assert captures and all(u["outcome"] == "rejected" for u in captures)
    assert result["invariants"]["held_sum_minor"] == result["invariants"]["hold_accounts_minor"]


def test_expired_hold_cannot_be_captured(sf):
    db = sf()
    try:
        mint = Account(name="Mint", is_system=True)
        payer = Account(name="payer")
        payee = Account(name="payee")
        db.add_all([mint, payer, payee])
        db.commit()
        ledger.post_transfer(db, mint.id, payer.id, 10_000, "fund")
        hold = ledger.hold(db, payer.id, payee.id, 5_000, "hold-x", ttl_seconds=-1)
        with pytest.raises(ledger.HoldExpired):
            ledger.capture(db, hold.id, 5_000, "cap-x")
        assert db.get(Transfer, hold.id).status == "held"
        # the sweeper is what releases it, and it happens exactly once
        assert ledger.expire_due_holds(db) == 1
        assert ledger.expire_due_holds(db) == 0
        assert db.get(Transfer, hold.id).status == "expired"
        assert ledger.get_balance(db, payer.id) == 10_000
        assert ledger.get_balance(db, payee.id) == 0
        assert ledger.verify_audit_chain(db) is True
    finally:
        db.close()


def test_capture_then_void_is_a_conflict(sf):
    db = sf()
    try:
        mint = Account(name="Mint", is_system=True)
        payer = Account(name="payer")
        payee = Account(name="payee")
        db.add_all([mint, payer, payee])
        db.commit()
        ledger.post_transfer(db, mint.id, payer.id, 10_000, "fund")
        hold = ledger.hold(db, payer.id, payee.id, 5_000, "hold-c")
        ledger.capture(db, hold.id, 5_000, "cap-c")
        with pytest.raises(ledger.HoldConflict):
            ledger.void(db, hold.id, "void-c")
        assert ledger.get_balance(db, payee.id) == 5_000
    finally:
        db.close()


def test_retry_helper_counts_serialization_failures(sf):
    db = sf()
    calls = []

    class FakeOrig:
        pgcode = "40001"

    class FakeError(Exception):
        orig = FakeOrig()

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise FakeError("could not serialize access")
        return "done"

    try:
        ledger.reset_counters()
        assert ledger._with_retry(db, flaky, sleep=lambda s: None) == "done"
        assert len(calls) == 3
        assert ledger.RETRY_STATS["lock_retries"] == 2
        assert ledger.RETRY_STATS["deadlock_retries"] == 0
    finally:
        db.close()


def test_retry_helper_does_not_swallow_real_errors(sf):
    db = sf()

    class FakeOrig:
        pgcode = "23505"  # unique violation: never retried

    class FakeError(Exception):
        orig = FakeOrig()

    def broken():
        raise FakeError("duplicate key")

    try:
        ledger.reset_counters()
        with pytest.raises(FakeError):
            ledger._with_retry(db, broken, sleep=lambda s: None)
        assert ledger.RETRY_STATS["lock_retries"] == 0
    finally:
        db.close()


def test_failure_after_staging_leaves_no_trace(sf, monkeypatch):
    """A crash between writing entries and writing the audit row must roll back
    everything: no half transfer, no orphan entries, chain still valid."""
    db = sf()
    try:
        mint = Account(name="Mint", is_system=True)
        payer = Account(name="payer")
        payee = Account(name="payee")
        db.add_all([mint, payer, payee])
        db.commit()
        ledger.post_transfer(db, mint.id, payer.id, 10_000, "fund")
        before = (
            db.execute(select(func.count(Entry.id))).scalar_one(),
            db.execute(select(func.count(Transfer.id))).scalar_one(),
            db.execute(select(func.count(AuditLog.seq))).scalar_one(),
        )

        def boom(*args, **kwargs):
            raise RuntimeError("simulated crash mid-transaction")

        monkeypatch.setattr(ledger, "_append_audit", boom)
        with pytest.raises(RuntimeError):
            ledger.post_transfer(db, payer.id, payee.id, 1_000, "crash-1")
        db.rollback()
        monkeypatch.undo()

        after = (
            db.execute(select(func.count(Entry.id))).scalar_one(),
            db.execute(select(func.count(Transfer.id))).scalar_one(),
            db.execute(select(func.count(AuditLog.seq))).scalar_one(),
        )
        assert after == before
        assert ledger.get_balance(db, payer.id) == 10_000
        assert ledger.verify_audit_chain(db) is True
        # and the key was never consumed: the retry is a fresh transfer
        assert ledger.post_transfer(db, payer.id, payee.id, 1_000, "crash-1").amount == 1_000
    finally:
        db.close()


def test_no_application_lock_on_postgres(sf):
    """The database must do the locking on PostgreSQL; an app-level lock there
    would hide a real race and would not hold across processes."""
    db = sf()
    try:
        lock = ledger._mutex_for(db, "acct-a", "acct-b")
        if db.bind.dialect.name == "sqlite":
            assert isinstance(lock, type(ledger._write_lock))
        else:
            assert isinstance(lock, ledger._NullLock)
    finally:
        db.close()


def test_mixed_workload_reports_its_seed(sf):
    first = scenarios.run("mixed", sf, units=10, seed=1234)
    second = scenarios.run("mixed", sf, units=10, seed=1234)
    assert first["seed"] == 1234 and second["seed"] == 1234
    assert [u["kind"] for u in first["units"]] == [u["kind"] for u in second["units"]]
