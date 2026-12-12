"""Server-side concurrency scenarios.

One race proves one thing. These five each run real threads against the real
ledger code path (the same functions the API calls), then sweep the invariants
that must hold no matter who won:

    sum of all entries == 0                 (double-entry survived)
    no user account below zero              (no overspend anywhere)
    audit chain valid and linear            (no forked history)
    every transfer has exactly two legs     (no half-written transfer)
    no idempotency key maps to two transfers (no double charge)

The API exposes them under /demo/scenarios, the Race lab renders the units and
verdicts, and the test suite runs the same functions on SQLite and PostgreSQL,
so what the demo shows is what the tests assert.
"""
from __future__ import annotations

import random
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import func, select

from . import ledger
from .models import Account, Entry, IdempotencyKey, Transfer

MAX_UNITS = 60


# ------------------------------------------------------------------ helpers


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _account(db, name: str, system: bool = False, currency: str = "INR") -> Account:
    acct = db.execute(
        select(Account).where(Account.name == name, Account.currency == currency)
    ).scalar_one_or_none()
    if acct is None:
        acct = Account(name=name, currency=currency, is_system=system)
        db.add(acct)
        db.commit()
    return acct


def _balance(db, account_id: str) -> int:
    return int(db.execute(
        select(func.coalesce(func.sum(Entry.amount), 0)).where(Entry.account_id == account_id)
    ).scalar_one())


def _reset(sf, payer_name: str, payee_name: str, tag: str):
    """Sweep both scenario accounts back to Mint so every run starts clean."""
    db = sf()
    try:
        mint = _account(db, "Mint", system=True)
        payer = _account(db, payer_name)
        payee = _account(db, payee_name)
        for acct in (payer, payee):
            bal = _balance(db, acct.id)
            if bal > 0:
                ledger.post_transfer(db, acct.id, mint.id, bal,
                                     f"scenario:sweep:{tag}:{acct.id[:6]}:{time.time_ns()}",
                                     "scenario reset")
        return mint.id, payer.id, payee.id
    finally:
        db.close()


def _fund(db, mint_id: str, account_id: str, amount: int, tag: str) -> None:
    if amount > 0:
        ledger.post_transfer(db, mint_id, account_id, amount,
                             f"scenario:fund:{tag}:{time.time_ns()}", "scenario funding")


def _run_units(session_factory, jobs: list[tuple[str, str, object]], timeout: float = 90.0) -> list[dict]:
    """Run one thread per job, all released at the same instant by a barrier.

    jobs: (label, kind, fn) where fn(db) does the work and may return a short
    detail string. Expected ledger refusals become "rejected"; anything else
    becomes "error" so the verdicts can catch it.
    """
    n = len(jobs)
    results: list[dict | None] = [None] * n
    barrier = threading.Barrier(n)

    def worker(i: int, label: str, kind: str, fn) -> None:
        db = session_factory()
        try:
            try:
                barrier.wait(timeout=30)
            except threading.BrokenBarrierError:
                pass
            started = time.perf_counter()
            try:
                detail = fn(db) or ""
                outcome = "ok"
            except ledger.LedgerError as exc:
                detail, outcome = str(exc) or type(exc).__name__, "rejected"
            except Exception as exc:  # noqa: BLE001 - surface anything unexpected as a failure
                detail, outcome = f"{type(exc).__name__}: {exc}", "error"
            results[i] = {
                "i": i, "label": label, "kind": kind, "outcome": outcome,
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "detail": detail,
            }
        finally:
            db.close()

    threads = [threading.Thread(target=worker, args=(i, label, kind, fn), daemon=True)
               for i, (label, kind, fn) in enumerate(jobs)]
    for t in threads:
        t.start()
    deadline = time.perf_counter() + timeout
    for t in threads:
        t.join(max(0.1, deadline - time.perf_counter()))
    for i, row in enumerate(results):
        if row is None:
            results[i] = {"i": i, "label": jobs[i][0], "kind": jobs[i][1],
                          "outcome": "error", "ms": None,
                          "detail": "did not finish before the scenario timeout"}
    return results  # type: ignore[return-value]


def _invariants(session_factory) -> dict:
    db = session_factory()
    try:
        entries_sum = int(db.execute(
            select(func.coalesce(func.sum(Entry.amount), 0))
        ).scalar_one())
        rows = db.execute(
            select(Account.name, func.coalesce(func.sum(Entry.amount), 0))
            .join(Entry, Entry.account_id == Account.id, isouter=True)
            .where(Account.is_system.is_(False))
            .group_by(Account.id, Account.name)
        ).all()
        negatives = [{"account": name, "balance": int(bal)} for name, bal in rows if int(bal or 0) < 0]
        by_status = {s: int(c) for s, c in db.execute(
            select(Transfer.status, func.count()).group_by(Transfer.status)
        )}
        bad_legs = int(db.execute(
            select(func.count()).select_from(
                select(Transfer.id)
                .join(Entry, Entry.transfer_id == Transfer.id)
                .group_by(Transfer.id)
                .having(func.count(Entry.id) != 2)
                .subquery()
            )
        ).scalar_one())
        held_sum = int(db.execute(
            select(func.coalesce(func.sum(Transfer.amount), 0))
            .where(Transfer.status == "held")
        ).scalar_one())
        hold_accounts = int(db.execute(
            select(func.coalesce(func.sum(Entry.amount), 0))
            .join(Account, Entry.account_id == Account.id)
            .where(Account.is_system.is_(True), Account.name.like("HOLD:%"))
        ).scalar_one())
        dup_keys = int(db.execute(
            select(func.count()).select_from(
                select(IdempotencyKey.key).group_by(IdempotencyKey.key)
                .having(func.count() > 1).subquery()
            )
        ).scalar_one())
        return {
            "entries_sum_minor": entries_sum,
            "negative_balances": negatives,
            "audit_chain_valid": ledger.verify_audit_chain(db),
            "transfers_by_status": by_status,
            "transfers_without_two_legs": bad_legs,
            "duplicate_idempotency_keys": dup_keys,
            "held_sum_minor": held_sum,
            "hold_accounts_minor": hold_accounts,
        }
    finally:
        db.close()


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"check": name, "ok": bool(ok), "detail": detail}


def _finish(scenario: dict, units: list[dict], verdicts: list[dict],
            started: float, session_factory) -> dict:
    inv = _invariants(session_factory)
    verdicts = list(verdicts) + [
        _check("entries sum to zero", inv["entries_sum_minor"] == 0,
               f"sum of every entry = {inv['entries_sum_minor']}"),
        _check("no account below zero", not inv["negative_balances"],
               "all user balances >= 0" if not inv["negative_balances"]
               else f"{len(inv['negative_balances'])} negative: {inv['negative_balances'][:3]}"),
        _check("audit chain valid", inv["audit_chain_valid"],
               "recomputed every hash, chain is linear" if inv["audit_chain_valid"]
               else "chain broken or forked"),
        _check("every transfer has two legs", inv["transfers_without_two_legs"] == 0,
               f"{inv['transfers_without_two_legs']} transfers with != 2 entries"),
        _check("no key charged twice", inv["duplicate_idempotency_keys"] == 0,
               f"{inv['duplicate_idempotency_keys']} keys map to more than one transfer"),
        _check("held money matches the hold accounts",
               inv["held_sum_minor"] == inv["hold_accounts_minor"],
               f"pending holds {inv['held_sum_minor']} vs HOLD accounts "
               f"{inv['hold_accounts_minor']}"),
    ]
    counts = {"ok": 0, "rejected": 0, "error": 0}
    for u in units:
        counts[u["outcome"]] = counts.get(u["outcome"], 0) + 1
    return {
        **scenario,
        "ran_at": _iso(),
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "units_total": len(units),
        "units": units,
        "counts": counts,
        "verdicts": verdicts,
        "invariants": inv,
        "passed": all(v["ok"] for v in verdicts),
    }


# --------------------------------------------------------------- scenarios


def _overspend(sf, units: int, stamp: str, seed: int | None = None) -> dict:
    n = max(4, min(units, 50))
    mint_id, payer, payee = _reset(sf, "Race payer", "Race payee", "overspend")
    db = sf()
    try:
        _fund(db, mint_id, payer, n * 100, "overspend")
    finally:
        db.close()

    def debit(i: int):
        def fn(db):
            ledger.post_transfer(db, payer, payee, 100, f"overspend:{stamp}:{i}", f"Debit {i + 1}")
            return "committed"
        return fn

    jobs = [(f"debit {i + 1}", "debit", debit(i)) for i in range(2 * n)]
    started = time.perf_counter()
    rows = _run_units(sf, jobs)
    db = sf()
    try:
        payer_bal, payee_bal = _balance(db, payer), _balance(db, payee)
    finally:
        db.close()
    verdicts = [
        _check(f"exactly {n} of {2 * n} debits accepted",
               sum(1 for r in rows if r["outcome"] == "ok") == n,
               f"{sum(1 for r in rows if r['outcome'] == 'ok')} accepted"),
        _check(f"the other {n} refused cleanly",
               sum(1 for r in rows if r["outcome"] == "rejected") == n,
               f"{sum(1 for r in rows if r['outcome'] == 'rejected')} rejected with a funds error"),
        _check("no request errored", not any(r["outcome"] == "error" for r in rows),
               f"{sum(1 for r in rows if r['outcome'] == 'error')} unexpected errors"),
        _check("payer ends at zero", payer_bal == 0, f"payer balance {payer_bal}"),
        _check("payee received exactly the funding", payee_bal == n * 100, f"payee balance {payee_bal}"),
    ]
    return _finish({
        "scenario": "overspend",
        "title": "Overspend race",
        "blurb": f"Fund exactly {n} units, fire {2 * n} debits of one unit at once.",
        "why": "The balance is summed inside the lock, so a request that loses the "
               "race re-reads and is refused. Nothing is ever overdrawn, and there is "
               "no negative balance to unwind afterwards.",
        "interview_line": "The guarantee is not speed, it is that the sum of entries stays "
                          "zero and no balance goes negative under concurrent writers.",
    }, rows, verdicts, started, sf)


def _deadlock(sf, units: int, stamp: str, seed: int | None = None) -> dict:
    half = max(6, min(units, MAX_UNITS) // 2)
    mint_id, a, b = _reset(sf, "Deadlock A", "Deadlock B", "deadlock")
    db = sf()
    try:
        _fund(db, mint_id, a, 50_000, "deadlock")
        _fund(db, mint_id, b, 50_000, "deadlock")
    finally:
        db.close()

    def job(i: int, src: str, dst: str, label: str):
        def fn(db):
            ledger.post_transfer(db, src, dst, 1_000, f"deadlock:{stamp}:{label}", label)
            return "committed"
        return fn

    jobs = []
    for i in range(half):
        jobs.append((f"A to B {i + 1}", "a-to-b", job(i, a, b, f"ab-{i}")))
        jobs.append((f"B to A {i + 1}", "b-to-a", job(i, b, a, f"ba-{i}")))
    started = time.perf_counter()
    rows = _run_units(sf, jobs)
    db = sf()
    try:
        bal_a, bal_b = _balance(db, a), _balance(db, b)
    finally:
        db.close()
    errors = [r for r in rows if r["outcome"] == "error"]
    verdicts = [
        _check("no deadlock, no lock timeout", not errors,
               f"{len(errors)} errors" if errors else
               f"all {len(rows)} opposite-direction transfers finished"),
        _check("both directions committed", all(r["outcome"] == "ok" for r in rows),
               f"{sum(1 for r in rows if r['outcome'] == 'ok')} of {len(rows)} committed"),
        _check("money came back to where it started",
               bal_a == 50_000 and bal_b == 50_000,
               f"A {bal_a}, B {bal_b} after {half} transfers each way"),
    ]
    return _finish({
        "scenario": "deadlock",
        "title": "Opposite directions",
        "blurb": f"{half} transfers A to B and {half} B to A, all at the same instant.",
        "why": "Two transfers touching the same pair in opposite directions are the "
               "classic deadlock: each holds one row and wants the other. Account rows "
               "are locked in sorted id order, so both take the same lock first and one "
               "simply waits.",
        "interview_line": "Deterministic lock ordering turns a possible deadlock into a "
                          "queue. I test it with both directions firing at once, not just one.",
    }, rows, verdicts, started, sf)


def _hold_race(sf, units: int, stamp: str, seed: int | None = None) -> dict:
    per_side = max(3, min(units, MAX_UNITS) // 2)
    mint_id, payer, payee = _reset(sf, "Hold payer", "Hold payee", "hold")
    db = sf()
    try:
        _fund(db, mint_id, payer, 50_000, "hold")
        hold = ledger.hold(db, payer, payee, 50_000, f"holdrace:{stamp}:hold", "Pre-auth")
        hold_id = hold.id
    finally:
        db.close()

    def capture(i: int):
        def fn(db):
            ledger.capture(db, hold_id, 50_000, f"holdrace:{stamp}:cap:{i}")
            return "captured"
        return fn

    def void(i: int):
        def fn(db):
            ledger.void(db, hold_id, f"holdrace:{stamp}:void:{i}")
            return "voided"
        return fn

    jobs = [(f"capture {i + 1}", "capture", capture(i)) for i in range(per_side)]
    jobs += [(f"void {i + 1}", "void", void(i)) for i in range(per_side)]
    started = time.perf_counter()
    rows = _run_units(sf, jobs)
    db = sf()
    try:
        hold_row = db.get(Transfer, hold_id)
        status = hold_row.status
        payer_bal, payee_bal = _balance(db, payer), _balance(db, payee)
    finally:
        db.close()
    winners = [r for r in rows if r["outcome"] == "ok"]
    verdicts = [
        _check("exactly one settlement won", len(winners) == 1,
               f"{len(winners)} of {len(rows)} attempts settled the hold"),
        _check("the rest were refused, not errored",
               all(r["outcome"] == "rejected" for r in rows if r["outcome"] != "ok"),
               f"{sum(1 for r in rows if r['outcome'] == 'rejected')} rejected cleanly"),
        _check("hold ended in a final state", status in ("captured", "voided"),
               f"hold status is '{status}'"),
        _check("money moved exactly once",
               (status == "captured" and payee_bal == 50_000 and payer_bal == 0)
               or (status == "voided" and payer_bal == 50_000 and payee_bal == 0),
               f"payer {payer_bal}, payee {payee_bal}, status {status}"),
    ]
    return _finish({
        "scenario": "hold-race",
        "title": "Capture vs void",
        "blurb": f"One hold, then {per_side} captures and {per_side} voids at once.",
        "why": "Authorise once, settle once. Capture and void both lock the hold row "
               "first, so one of them wins and the other sees a hold that is no longer "
               "'held'. A double capture would be a double charge.",
        "interview_line": "The hold row is the arbitration point: whoever locks it first "
                          "decides, everyone else gets a clean 409.",
    }, rows, verdicts, started, sf)


def _same_key(sf, units: int, stamp: str, seed: int | None = None) -> dict:
    n = max(5, min(units, MAX_UNITS))
    mint_id, payer, payee = _reset(sf, "Retry payer", "Retry payee", "samekey")
    db = sf()
    try:
        _fund(db, mint_id, payer, 200_000, "samekey")
    finally:
        db.close()
    key = f"samekey:{stamp}"
    seen: list[str] = []
    seen_lock = threading.Lock()

    def caller(i: int):
        def fn(db):
            t = ledger.post_transfer(db, payer, payee, 12_345, key, "Same request, 50 callers")
            with seen_lock:
                seen.append(t.id)
            return f"transfer {t.id[:8]}"
        return fn

    jobs = [(f"caller {i + 1}", "retry", caller(i)) for i in range(n)]
    started = time.perf_counter()
    rows = _run_units(sf, jobs)
    db = sf()
    try:
        count = int(db.execute(
            select(func.count(Transfer.id)).where(Transfer.idempotency_key == key)
        ).scalar_one())
        payer_bal, payee_bal = _balance(db, payer), _balance(db, payee)
    finally:
        db.close()
    verdicts = [
        _check(f"all {n} callers succeeded", all(r["outcome"] == "ok" for r in rows),
               f"{sum(1 for r in rows if r['outcome'] == 'ok')} ok, "
               f"{sum(1 for r in rows if r['outcome'] == 'error')} errors"),
        _check("every caller got the same transfer", len(set(seen)) == 1,
               f"{len(set(seen))} distinct transfer ids across {len(seen)} callers"),
        _check("one transfer row exists", count == 1, f"{count} rows for that key"),
        _check("charged once", payer_bal == 200_000 - 12_345 and payee_bal == 12_345,
               f"payer {payer_bal}, payee {payee_bal}"),
    ]
    return _finish({
        "scenario": "same-key",
        "title": "50 retries, one charge",
        "blurb": f"{n} identical requests with the same idempotency key, fired together.",
        "why": "A client retries because it never saw the response. The key is re-checked "
               "inside the lock and the unique constraint settles the rest, so every "
               "caller gets the same transfer instead of a second charge.",
        "interview_line": "Idempotency is not a cache, it is a constraint: the database "
                          "decides who created the transfer, everyone else reads it back.",
    }, rows, verdicts, started, sf)


def _mixed(sf, units: int, stamp: str, seed: int | None = None) -> dict:
    n = max(8, min(units, MAX_UNITS))
    names = ["Mixed A", "Mixed B", "Mixed C", "Mixed D"]
    mint_id, _, _ = _reset(sf, names[0], names[1], "mixed")
    db = sf()
    try:
        accts = [_account(db, nm).id for nm in names]
        for acct_id in accts:
            bal = _balance(db, acct_id)
            if bal < 100_000:
                _fund(db, mint_id, acct_id, 100_000 - bal, "mixed")
    finally:
        db.close()

    # Build the plan up front with one seeded RNG, so the mix is balanced and
    # the same run is reproducible. Threads only execute their own step.
    run_seed = 4242 if seed is None else int(seed)
    rnd = random.Random(run_seed)
    kinds = ["transfer", "hold-capture", "hold-void", "dupe", "overdraw"] * (n // 5 + 1)
    rnd.shuffle(kinds)
    plan = []
    for i in range(n):
        src, dst = rnd.sample(accts, 2)
        plan.append({
            "i": i, "kind": kinds[i], "src": src, "dst": dst,
            "amount": rnd.randrange(100, 2_500),
            "hold": rnd.randrange(500, 2_000),
            "part": rnd.random(),
        })

    refused: list[int] = []
    attempted_overdrafts: list[int] = []
    dup_ok: list[bool] = []
    ops_done: set[str] = set()
    guard = threading.Lock()

    def unit(step: dict):
        def fn(db):
            i, kind = step["i"], step["kind"]
            src, dst = step["src"], step["dst"]
            if kind == "transfer":
                ledger.post_transfer(db, src, dst, step["amount"],
                                     f"mixed:{stamp}:{i}", f"Mixed transfer {i}")
                return "transfer"
            if kind == "hold-capture":
                hold = ledger.hold(db, src, dst, step["hold"],
                                   f"mixed:{stamp}:h{i}", f"Mixed hold {i}")
                ledger.capture(db, hold.id, max(1, int(step["hold"] * step["part"])),
                               f"mixed:{stamp}:c{i}")
                return "hold then capture"
            if kind == "hold-void":
                hold = ledger.hold(db, src, dst, step["hold"],
                                   f"mixed:{stamp}:hv{i}", f"Mixed hold-void {i}")
                ledger.void(db, hold.id, f"mixed:{stamp}:v{i}")
                return "hold then void"
            if kind == "dupe":
                key = f"mixed:{stamp}:dup{i}"
                t1 = ledger.post_transfer(db, src, dst, 700, key, f"Mixed duplicate {i}")
                t2 = ledger.post_transfer(db, src, dst, 700, key, f"Mixed duplicate {i}")
                with guard:
                    dup_ok.append(t1.id == t2.id)
                return "duplicate key retry"
            # deliberate overdraft: must be refused, never partially written
            with guard:
                attempted_overdrafts.append(i)
            try:
                ledger.post_transfer(db, src, dst, 50_000_000,
                                     f"mixed:{stamp}:od{i}", f"Mixed overdraft {i}")
            except ledger.InsufficientFunds:
                with guard:
                    refused.append(i)
                raise
            return "overdraft that should have failed"
        return fn

    jobs = [(f"{step['kind']} {step['i'] + 1}", step["kind"], unit(step)) for step in plan]
    started = time.perf_counter()
    rows = _run_units(sf, jobs)
    for r in rows:
        if r["outcome"] == "ok":
            ops_done.add(r["detail"])
    errors = [r for r in rows if r["outcome"] == "error"]
    verdicts = [
        _check("no unexpected errors", not errors,
               "every unit either committed or was refused by the ledger" if not errors
               else f"{len(errors)} errors, first: {errors[0]['detail']}"),
        _check("every deliberate overdraft was refused",
               len(attempted_overdrafts) == len(refused) and len(refused) > 0,
               f"{len(attempted_overdrafts)} overdrafts attempted, {len(refused)} refused"),
        _check("duplicate-key retries never charged twice", all(dup_ok) and bool(dup_ok),
               f"{len(dup_ok)} retry pairs, all returned the same transfer"),
        _check("the workload really was mixed", len(ops_done) >= 4,
               f"{len(ops_done)} distinct operation types committed: {sorted(ops_done)}"),
    ]
    return _finish({
        "scenario": "mixed",
        "seed": run_seed,
        "title": "Mixed workload",
        "blurb": f"{n} workers doing transfers, holds, captures, voids, retries and overdrafts.",
        "why": "Real traffic is not one clean race. This one hammers every write path at "
               "once and then checks the invariants the ledger promises: total zero, no "
               "negative balance, linear audit chain, two legs per transfer.",
        "interview_line": "The invariant sweep at the end is the actual test: the schedule "
                          "is random, the guarantees are not.",
    }, rows, verdicts, started, sf)


def _hold_expiry(sf, units: int, stamp: str, seed: int | None = None) -> dict:
    """A hold that has already expired, then captures and sweeps racing for it."""
    per = max(3, min(units, MAX_UNITS) // 2)
    mint_id, payer, payee = _reset(sf, "Expiry payer", "Expiry payee", "expiry")
    db = sf()
    try:
        _fund(db, mint_id, payer, 50_000, "expiry")
        hold = ledger.hold(db, payer, payee, 50_000, f"expiry:{stamp}:hold",
                           "Expired pre-auth", ttl_seconds=-1)
        hold_id = hold.id
    finally:
        db.close()

    def capture(i: int):
        def fn(db):
            ledger.capture(db, hold_id, 50_000, f"expiry:{stamp}:cap:{i}")
            return "captured"
        return fn

    def sweep(i: int):
        def fn(db):
            return f"released {ledger.expire_due_holds(db, limit=5)}"
        return fn

    jobs = [(f"capture {i + 1}", "capture", capture(i)) for i in range(per)]
    jobs += [(f"sweep {i + 1}", "sweep", sweep(i)) for i in range(per)]
    started = time.perf_counter()
    rows = _run_units(sf, jobs)
    db = sf()
    try:
        hold_row = db.get(Transfer, hold_id)
        status = hold_row.status
        releases = int(db.execute(
            select(func.count(Transfer.id))
            .where(Transfer.hold_id == hold_id, Transfer.status == "released")
        ).scalar_one())
        payer_bal, payee_bal = _balance(db, payer), _balance(db, payee)
    finally:
        db.close()
    captures = [r for r in rows if r["kind"] == "capture"]
    verdicts = [
        _check("no capture beat the expiry",
               all(r["outcome"] != "ok" for r in captures),
               f"{sum(1 for r in captures if r['outcome'] == 'ok')} of {len(captures)} "
               f"captures settled an expired hold"),
        _check("every capture refused cleanly",
               all(r["outcome"] == "rejected" for r in captures),
               f"{sum(1 for r in captures if r['outcome'] == 'rejected')} rejected, "
               f"{sum(1 for r in captures if r['outcome'] == 'error')} errored"),
        _check("hold ended expired", status == "expired", f"hold status is '{status}'"),
        _check("released exactly once", releases == 1,
               f"{releases} release transfers point at this hold"),
        _check("money went back to the payer",
               payer_bal == 50_000 and payee_bal == 0,
               f"payer {payer_bal}, payee {payee_bal}"),
    ]
    return _finish({
        "scenario": "hold-expiry",
        "title": "Hold expiry vs capture",
        "blurb": f"One hold whose TTL has passed, then {per} captures and {per} sweeps at once.",
        "why": "An authorisation has a deadline. Capture refuses an expired hold and the "
               "sweeper releases it with a conditional state transition, so the two can "
               "race without both winning and without leaking a reservation.",
        "interview_line": "Expiry is a state transition, not a background hope: the UPDATE "
                          "that flips held to expired is the same arbitration point a "
                          "capture has to pass.",
    }, rows, verdicts, started, sf)


_SCENARIOS = {
    "overspend": _overspend,
    "deadlock": _deadlock,
    "hold-race": _hold_race,
    "same-key": _same_key,
    "mixed": _mixed,
    "hold-expiry": _hold_expiry,
}

CATALOG = [
    {"id": "overspend", "title": "Overspend race", "units": "2 x N debits",
     "blurb": "Fund exactly N units, then fire 2N debits of one unit at the same instant.",
     "why": "Balance is read inside the lock, so losers re-read and are refused. No overdraft."},
    {"id": "deadlock", "title": "Opposite directions", "units": "60 transfers",
     "blurb": "Half the transfers A to B, half B to A, all released together.",
     "why": "Sorted lock order turns a would-be deadlock into a queue."},
    {"id": "hold-race", "title": "Capture vs void", "units": "20 settlements",
     "blurb": "One authorisation, then captures and voids racing to settle it.",
     "why": "The hold row arbitrates: exactly one settlement wins, the rest get 409."},
    {"id": "same-key", "title": "50 retries, one charge", "units": "50 callers",
     "blurb": "Fifty identical requests with one idempotency key, fired together.",
     "why": "The unique constraint decides the winner; everyone reads back the same transfer."},
    {"id": "hold-expiry", "title": "Hold expiry vs capture", "units": "20 units",
     "blurb": "An expired authorisation, then captures and sweeps racing to settle it.",
     "why": "Expiry is a conditional state transition, so a capture and a sweeper cannot both win."},
    {"id": "mixed", "title": "Mixed workload", "units": "48 workers",
     "blurb": "Transfers, holds, captures, voids, retries and overdrafts all at once.",
     "why": "Random schedule, fixed invariants: total zero, no negative balance, chain valid."},
]


DEFAULT_UNITS = {"overspend": 24, "deadlock": 60, "hold-race": 20, "same-key": 50,
                 "mixed": 48, "hold-expiry": 20}


def run(name: str, session_factory, units: int | None = None,
        seed: int | None = None) -> dict:
    """Run one scenario end to end and return its units, verdicts and invariants.

    seed makes the random workload reproducible: the result echoes it back, so a
    failure can be re-run with the same schedule.
    """
    fn = _SCENARIOS.get(name)
    if fn is None:
        raise KeyError(name)
    return fn(session_factory, units or DEFAULT_UNITS.get(name, 24),
              f"{time.time_ns()}", seed)
