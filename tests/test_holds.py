"""Day 2: hold / capture / void lifecycle, plus the cheap audit fixes:
idempotency race handling and currency enforcement."""
import os
import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import ledger
from app.db import Base
from app.models import Account


@pytest.fixture()
def db():
    url = os.environ.get("DATABASE_URL")
    if url:
        engine = create_engine(url)
        Base.metadata.drop_all(engine)
    else:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                               poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = Session()
    yield session
    session.close()


def make_account(db, name, currency="INR", is_system=False):
    a = Account(name=name, currency=currency, is_system=is_system)
    db.add(a)
    db.commit()
    return a


def funded_pair(db, amount=10_000):
    mint = make_account(db, "mint", is_system=True)
    alice = make_account(db, "alice")
    bob = make_account(db, "bob")
    ledger.post_transfer(db, mint.id, alice.id, amount, "seed-1")
    return mint, alice, bob


def test_hold_reserves_funds(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    assert h.status == "held"
    assert ledger.get_balance(db, alice.id) == 7_000  # reserved money is gone from alice
    assert ledger.get_balance(db, bob.id) == 0        # but not yet with bob


def test_capture_full(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    cap = ledger.capture(db, h.id, 3_000, "cap-1")
    assert cap.status == "captured" and cap.hold_id == h.id
    assert ledger.get_balance(db, bob.id) == 3_000
    assert ledger.get_balance(db, alice.id) == 7_000
    assert db.get(type(h), h.id).status == "captured"


def test_partial_capture_releases_remainder(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    ledger.capture(db, h.id, 2_000, "cap-1")
    assert ledger.get_balance(db, bob.id) == 2_000
    assert ledger.get_balance(db, alice.id) == 8_000  # 1_000 remainder auto-released


def test_capture_more_than_held_rejected(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    with pytest.raises(ledger.LedgerError):
        ledger.capture(db, h.id, 3_001, "cap-1")


def test_second_capture_rejected(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    ledger.capture(db, h.id, 1_000, "cap-1")
    with pytest.raises(ledger.LedgerError):
        ledger.capture(db, h.id, 1_000, "cap-2")
    with pytest.raises(ledger.LedgerError):
        ledger.void(db, h.id, "void-1")


def test_void_releases_full_amount(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    rel = ledger.void(db, h.id, "void-1")
    assert rel.status == "released"
    assert ledger.get_balance(db, alice.id) == 10_000
    assert ledger.get_balance(db, bob.id) == 0
    assert db.get(type(h), h.id).status == "voided"
    with pytest.raises(ledger.LedgerError):
        ledger.capture(db, h.id, 1_000, "cap-1")


def test_hold_idempotent_retry(db):
    _, alice, bob = funded_pair(db)
    h1 = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    h2 = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    assert h1.id == h2.id
    assert ledger.get_balance(db, alice.id) == 7_000  # reserved once


def test_capture_idempotent_retry(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    c1 = ledger.capture(db, h.id, 3_000, "cap-1")
    c2 = ledger.capture(db, h.id, 3_000, "cap-1")
    assert c1.id == c2.id
    assert ledger.get_balance(db, bob.id) == 3_000  # paid once


def test_hold_insufficient_funds(db):
    _, alice, bob = funded_pair(db, amount=100)
    with pytest.raises(ledger.InsufficientFunds):
        ledger.hold(db, alice.id, bob.id, 101, "hold-1")


def test_currency_mismatch_rejected(db):
    mint = make_account(db, "mint", is_system=True)
    inr = make_account(db, "alice", currency="INR")
    usd = make_account(db, "bob", currency="USD")
    ledger.post_transfer(db, mint.id, inr.id, 1_000, "seed-1")
    with pytest.raises(ledger.LedgerError):
        ledger.post_transfer(db, inr.id, usd.id, 100, "t-1")
    with pytest.raises(ledger.LedgerError):
        ledger.hold(db, inr.id, usd.id, 100, "hold-1")


def test_same_key_race_charges_once(db):
    """Two parallel first-time requests with the same key: both callers get
    the same transfer, the account is charged exactly once."""
    _, alice, bob = funded_pair(db)
    results, lock = [], threading.Lock()

    def pay():
        s = type(db)(bind=db.bind)
        try:
            t = ledger.post_transfer(s, alice.id, bob.id, 500, "race-key")
            with lock:
                results.append(t.id)
        finally:
            s.close()

    threads = [threading.Thread(target=pay) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 8                # no caller crashed or errored
    assert len(set(results)) == 1           # everyone saw the same transfer
    check = type(db)(bind=db.bind)
    assert ledger.get_balance(check, alice.id) == 9_500  # charged once
    check.close()


def test_audit_chain_covers_hold_flow(db):
    _, alice, bob = funded_pair(db)
    h = ledger.hold(db, alice.id, bob.id, 3_000, "hold-1")
    ledger.capture(db, h.id, 2_000, "cap-1")
    assert ledger.verify_audit_chain(db) is True
