#!/usr/bin/env python3
"""Multi-process mixed load against a real database.

Each worker is a separate OS process with its own engine and pool, so nothing in
this process can serialise the writes: if the ledger is correct, the database is
doing the locking. Prints the seed, the outcome counts and the invariant sweep,
and exits non-zero if any invariant fails.

    python3 scripts/load_test.py --url postgresql+psycopg2://... --workers 4 --ops 40
    python3 scripts/load_test.py --url sqlite:////tmp/load.db --workers 3 --ops 30
"""
import argparse
import json
import os
import random
import sys
from multiprocessing import Process, Queue

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SEED_NAMES = ["Load A", "Load B", "Load C", "Load D"]
KINDS = ["transfer", "transfer", "hold-capture", "hold-void", "dupe", "overdraw"]


def worker(url: str, seed: int, ops: int, out: Queue) -> None:
    os.environ["DATABASE_URL"] = url
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from app import ledger
    from app.models import Account

    engine = create_engine(url, pool_size=5, max_overflow=5)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    rnd = random.Random(seed)
    counts = {"ok": 0, "rejected": 0, "error": 0}
    errors: list[str] = []

    db = Session()
    try:
        accts = [a.id for a in db.execute(
            select(Account).where(Account.is_system.is_(False),
                                  Account.name.in_(SEED_NAMES))
        ).scalars()]
    finally:
        db.close()

    for i in range(ops):
        db = Session()
        try:
            kind = rnd.choice(KINDS)
            src, dst = rnd.sample(accts, 2)
            key = f"load:{seed}:{i}"
            if kind == "transfer":
                ledger.post_transfer(db, src, dst, rnd.randrange(100, 2_000), key, "load")
            elif kind == "hold-capture":
                amount = rnd.randrange(500, 1_500)
                hold = ledger.hold(db, src, dst, amount, key + ":h", "load hold")
                ledger.capture(db, hold.id, rnd.randrange(100, amount + 1), key + ":c")
            elif kind == "hold-void":
                hold = ledger.hold(db, src, dst, rnd.randrange(500, 1_500), key + ":h", "load hold")
                ledger.void(db, hold.id, key + ":v")
            elif kind == "dupe":
                a = ledger.post_transfer(db, src, dst, 700, key, "load dupe")
                b = ledger.post_transfer(db, src, dst, 700, key, "load dupe")
                assert a.id == b.id, "duplicate key produced two transfers"
            else:
                try:
                    ledger.post_transfer(db, src, dst, 50_000_000, key, "load overdraft")
                except ledger.InsufficientFunds:
                    counts["rejected"] += 1
                    continue
                raise AssertionError("an overdraft was accepted")
            counts["ok"] += 1
        except ledger.LedgerError:
            counts["rejected"] += 1
        except Exception as exc:  # noqa: BLE001
            counts["error"] += 1
            if len(errors) < 5:
                errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            db.close()

    out.put({"counts": counts, "errors": errors})


def prepare(url: str) -> None:
    """Schema via migrations, then a funded account set (idempotent)."""
    os.environ["DATABASE_URL"] = url
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker

    from app import ledger
    from app.db import engine
    from app.migrate import run_migrations
    from app.models import Account

    run_migrations(url)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    db = Session()
    try:
        mint = db.execute(select(Account).where(Account.name == "Mint")).scalar_one_or_none()
        if mint is None:
            mint = Account(name="Mint", is_system=True)
            db.add(mint)
            db.commit()
        for name in SEED_NAMES:
            acct = db.execute(select(Account).where(Account.name == name)).scalar_one_or_none()
            if acct is None:
                acct = Account(name=name)
                db.add(acct)
                db.commit()
            balance = ledger.get_balance(db, acct.id)
            if balance < 100_000:
                ledger.post_transfer(db, mint.id, acct.id, 100_000 - balance,
                                     f"load:fund:{acct.id}:{balance}", "load funding")
    finally:
        db.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--ops", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    prepare(args.url)

    queue: Queue = Queue()
    procs = [
        Process(target=worker, args=(args.url, args.seed + n, args.ops, queue), daemon=False)
        for n in range(args.workers)
    ]
    for p in procs:
        p.start()
    results = [queue.get(timeout=300) for _ in procs]
    for p in procs:
        p.join(timeout=60)

    os.environ["DATABASE_URL"] = args.url
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import scenarios

    engine = create_engine(args.url, pool_size=5, max_overflow=5)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    inv = scenarios._invariants(Session)

    totals = {"ok": 0, "rejected": 0, "error": 0}
    errors: list[str] = []
    for r in results:
        for k, v in r["counts"].items():
            totals[k] += v
        errors.extend(r["errors"])

    checks = {
        "no_worker_errors": totals["error"] == 0,
        "entries_sum_zero": inv["entries_sum_minor"] == 0,
        "no_negative_balances": not inv["negative_balances"],
        "audit_chain_valid": inv["audit_chain_valid"],
        "two_legs_per_transfer": inv["transfers_without_two_legs"] == 0,
        "no_duplicate_keys": inv["duplicate_idempotency_keys"] == 0,
        "held_matches_hold_accounts": inv["held_sum_minor"] == inv["hold_accounts_minor"],
    }
    report = {
        "url": args.url.split("@")[-1],
        "seed": args.seed,
        "workers": args.workers,
        "ops_per_worker": args.ops,
        "counts": totals,
        "worker_errors": errors[:5],
        "checks": checks,
        "invariants": inv,
        "passed": all(checks.values()),
    }
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
