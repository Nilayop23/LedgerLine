"""Core ledger service: the part an interviewer will drill into.

Guarantees:
1. Double-entry: every transfer writes a debit and a credit of equal amount.
2. Idempotency: retrying with the same key returns the original transfer,
   never a duplicate charge. Same key + different payload -> 409.
   The key is re-checked inside the lock, and a unique-constraint race on
   commit is caught and resolved to the original transfer (PostgreSQL path).
3. Concurrency: accounts are locked in a deterministic order before balances
   are read. On PostgreSQL this is SELECT ... FOR UPDATE row locks; on
   SQLite a single process-wide write lock stands in (SQLite allows one
   writer at a time anyway).
4. Audit: every state change appends to a hash-chained audit log. The chain
   has exactly one writer at a time (a transaction-scoped advisory lock on
   PostgreSQL, the write lock on SQLite). Without that, two concurrent
   transfers touching different accounts both read the same tail row and
   both chain onto it, which forks the chain: the money is still correct but
   /audit/verify fails. Found by the mixed-workload scenario, fixed here.
5. Retries: PostgreSQL can still abort a transaction with 40001
   (serialization_failure) or 40P01 (deadlock_detected). Both are safe to
   retry because the whole operation is one transaction and the idempotency
   key stops a retry from charging twice. Retries are bounded with backoff
   and counted in /metrics.
6. Holds expire. A hold carries expires_at; capture refuses an expired hold,
   and expire_due_holds() releases it with a conditional state transition, so
   a capture and a sweeper can race without both winning.

Hold design (README decision): hold(source, payee, amount) reserves funds for
a named payee by moving them into the per-currency system HOLD account.
capture(hold, amount <= held) pays the payee once and auto-releases the
remainder to the source. void(hold) releases the full amount. A hold allows
exactly one capture (partial allowed) and has no expiry in v1.
"""
import base64
import hashlib
import json
import os
import random
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .context import get_actor, principal_id
from .models import MAX_AMOUNT, Account, AuditLog, Entry, IdempotencyKey, Transfer

# SQLite has a single writer per database file, so one process-wide lock is
# both correct and enough: it serialises every write path in this process,
# which also keeps the audit chain linear.
_write_lock = threading.Lock()

# PostgreSQL: transaction-scoped advisory lock that gives the audit chain a
# single writer. Key is arbitrary but must stay stable.
AUDIT_CHAIN_LOCK = 7_392_119

GENESIS_HASH = "0" * 64

# PostgreSQL SQLSTATEs that mean "this transaction lost a race, run it again".
RETRYABLE_PGCODES = {"40001", "40P01"}
RETRY_ATTEMPTS = 5
RETRY_STATS = {"lock_retries": 0, "deadlock_retries": 0}
REPLAY_STATS = {"idempotent_replays": 0}
HOLD_TTL_SECONDS = int(os.environ.get("HOLD_TTL_SECONDS", "900"))


class LedgerError(Exception):
    """Base class for expected ledger failures (mapped to 4xx in the API)."""


class InsufficientFunds(LedgerError):
    pass


class ReversalConflict(LedgerError):
    """The transfer was already reversed, or cannot be reversed."""


class IdempotencyConflict(LedgerError):
    pass


class AccountNotFound(LedgerError):
    pass


class HoldNotFound(LedgerError):
    pass


class HoldConflict(LedgerError):
    """The hold is no longer in the state this request needs (already settled)."""


class HoldExpired(HoldConflict):
    """The authorisation passed its expiry before this request got to it."""


class TransferNotFound(LedgerError):
    pass


def reset_counters() -> None:
    """Tests only: start every counter from zero."""
    for key in RETRY_STATS:
        RETRY_STATS[key] = 0
    REPLAY_STATS["idempotent_replays"] = 0


def utcnow_naive() -> datetime:
    """Naive UTC, which is how SQLite hands datetimes back."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _pgcode(exc: Exception) -> str | None:
    orig = getattr(exc, "orig", None)
    for attr in ("pgcode", "sqlstate"):
        code = getattr(orig, attr, None)
        if code:
            return str(code)
    return None


def _with_retry(db: Session, fn, attempts: int = RETRY_ATTEMPTS, sleep=time.sleep):
    """Run fn, retrying only the two PostgreSQL errors that are safe to retry.

    Bounded exponential backoff with jitter. Every retry is counted so the
    dashboard can show that the system is contended, not broken.
    """
    delay = 0.01
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:
            code = _pgcode(exc)
            if code not in RETRYABLE_PGCODES or attempt == attempts:
                raise
            if code == "40P01":
                RETRY_STATS["deadlock_retries"] += 1
            else:
                RETRY_STATS["lock_retries"] += 1
            db.rollback()
            sleep(delay * (1 + random.random()))
            delay = min(delay * 2, 0.5)


def _claim_hold(db: Session, hold_id: str, from_status: str, to_status: str) -> int:
    """Conditional state transition: the UPDATE itself decides the winner.

    Read-then-write loses races (two sessions both read 'held' and both act).
    This statement only matches if the row is still in from_status, and the
    database serialises the two updates, so exactly one caller sees rowcount 1.
    """
    res = db.execute(
        update(Transfer)
        .where(Transfer.id == hold_id, Transfer.status == from_status)
        .values(status=to_status)
    )
    return int(res.rowcount or 0)


def _is_expired(hold_t: Transfer) -> bool:
    return hold_t.expires_at is not None and hold_t.expires_at <= utcnow_naive()


def _request_hash(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _mutex_for(db: Session, a: str, b: str):
    """Write serialisation that the database itself does not give us.

    SQLite: one writer for the whole process (it has no row locks).
    PostgreSQL: row locks do the work, so nothing extra here; the audit chain
    takes its own advisory lock in _append_audit.
    """
    if db.bind.dialect.name == "sqlite":
        return _write_lock
    return _NullLock()


def _lock_accounts(db: Session, *account_ids: str) -> dict[str, Account]:
    """Load accounts in a deterministic, locked order (sorted by id) so two
    parallel transfers touching the same accounts always lock in the same
    sequence and cannot deadlock."""
    ids = sorted(set(account_ids))
    stmt = select(Account).where(Account.id.in_(ids)).order_by(Account.id).with_for_update()
    accounts = {a.id: a for a in db.execute(stmt).scalars()}
    missing = [i for i in ids if i not in accounts]
    if missing:
        raise AccountNotFound(f"unknown account(s): {', '.join(missing)}")
    return accounts


def get_balance(db: Session, account_id: str) -> int:
    """Balance is derived from entries, never stored. Source of truth = the ledger.
    Deliberate tradeoff: O(entries) per read, in exchange for a single source of
    truth that can never disagree with history."""
    total = db.execute(
        select(func.coalesce(func.sum(Entry.amount), 0)).where(Entry.account_id == account_id)
    ).scalar_one()
    return int(total)


HASH_VERSION = 2


def _audit_hash(prev_hash: str, event_type: str, body: str, actor_id: str | None,
                auth_method: str, request_id: str | None) -> str:
    """v2 covers the actor as well as the payload, so the actor cannot be
    edited without breaking the chain. v1 (rows written before auth existed)
    is still verified with the old formula."""
    return hashlib.sha256(
        f"{prev_hash}|{event_type}|{body}|{actor_id or ''}|{auth_method}|{request_id or ''}".encode()
    ).hexdigest()


def append_audit(db: Session, event_type: str, payload: dict) -> None:
    """Public entry point: auth events go into the same chain as money moves."""
    _append_audit(db, event_type, payload)


def _append_audit(db: Session, event_type: str, payload: dict) -> None:
    db.flush()  # make pending audit rows visible: sessions run with autoflush=False
    actor = get_actor(db)
    if db.bind.dialect.name == "postgresql":
        # One chain writer at a time; released when this transaction commits.
        # Taken after the account row locks, always, so lock order stays
        # consistent and two transfers cannot deadlock on it.
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": AUDIT_CHAIN_LOCK})
    prev = db.execute(select(AuditLog.hash).order_by(AuditLog.seq.desc()).limit(1)).scalar_one_or_none()
    prev_hash = prev or GENESIS_HASH
    body = json.dumps(payload, sort_keys=True)
    digest = _audit_hash(prev_hash, event_type, body, actor.user_id,
                         actor.auth_method, actor.request_id)
    db.add(AuditLog(event_type=event_type, payload=body, prev_hash=prev_hash, hash=digest,
                    actor_id=actor.user_id, actor_role=actor.role,
                    auth_method=actor.auth_method, request_id=actor.request_id,
                    hash_version=HASH_VERSION))


def _existing_transfer(db: Session, key: str, req_hash: str,
                       pid: str | None = None) -> Transfer | None:
    row = db.get(IdempotencyKey, (pid or principal_id(db), key))
    if row is None:
        return None
    if row.request_hash != req_hash:
        raise IdempotencyConflict("idempotency key reused with a different request")
    REPLAY_STATS["idempotent_replays"] += 1
    return db.get(Transfer, row.transfer_id)


def _record_transfer(db: Session, from_acct: Account, to_acct: Account, amount: int,
                     key: str, req_hash: str, status: str, description: str = "",
                     entry_accounts: tuple | None = None, hold_id: str | None = None,
                     expires_at: datetime | None = None,
                     reverses_transfer_id: str | None = None) -> Transfer:
    """Write the Transfer row plus its two balanced Entries.

    entry_accounts overrides which accounts the entries hit: a hold names the
    economic source/payee on the Transfer but moves money source -> HOLD.
    """
    t = Transfer(
        idempotency_key=key,
        from_account_id=from_acct.id,
        to_account_id=to_acct.id,
        amount=amount,
        status=status,
        description=description,
        hold_id=hold_id,
        expires_at=expires_at,
        reverses_transfer_id=reverses_transfer_id,
    )
    db.add(t)
    db.flush()  # assign t.id before entries reference it
    e_from, e_to = entry_accounts or (from_acct, to_acct)
    db.add_all([
        Entry(transfer_id=t.id, account_id=e_from.id, amount=-amount),
        Entry(transfer_id=t.id, account_id=e_to.id, amount=+amount),
    ])
    # Keep the cached balance in step in the same transaction. A relative
    # UPDATE, not read-then-write, so concurrent writers cannot lose updates.
    db.execute(update(Account).where(Account.id == e_from.id).values(
        cached_balance_minor=Account.cached_balance_minor - amount))
    db.execute(update(Account).where(Account.id == e_to.id).values(
        cached_balance_minor=Account.cached_balance_minor + amount))
    _append_audit(db, f"transfer.{status}", {
        "transfer_id": t.id, "from": e_from.id, "to": e_to.id,
        "amount": amount, "hold_id": hold_id,
    })
    db.add(IdempotencyKey(principal_id=principal_id(db), key=key,
                          request_hash=req_hash, transfer_id=t.id))
    return t


def _record_and_commit(db: Session, key: str, req_hash: str, record) -> Transfer:
    """Run record() (which stages rows) and commit. A same-key race can
    surface at flush or at commit on PostgreSQL; both resolve to the
    transfer that won. Any other integrity error re-raises."""
    try:
        t = record()
        db.commit()
        return t
    except IntegrityError:
        db.rollback()
        winner = _existing_transfer(db, key, req_hash)
        if winner is not None:
            return winner
        raise


def _check_currency(a: Account, b: Account) -> None:
    if a.currency != b.currency:
        raise LedgerError(f"currency mismatch: {a.currency} vs {b.currency}")


def _hold_account(db: Session, currency: str) -> Account:
    """The per-currency system clearing account that holds reserved funds.

    Two processes can both find it missing and both try to insert it. A savepoint
    plus the partial unique index on (name, currency) for system accounts makes
    exactly one insert win; the loser reads the winner back. Before this, a
    multi-process load test produced two HOLD:INR accounts and split the
    reservations between them.
    """
    def find():
        return db.execute(
            select(Account).where(Account.is_system.is_(True),
                                  Account.name == f"HOLD:{currency}")
        ).scalars().first()

    acct = find()
    if acct is not None:
        return acct
    try:
        with db.begin_nested():
            acct = Account(name=f"HOLD:{currency}", currency=currency, is_system=True)
            db.add(acct)
        return acct
    except IntegrityError:
        existing = find()
        if existing is None:
            raise
        return existing


def post_transfer(db: Session, from_id: str, to_id: str, amount: int,
                  idempotency_key: str, description: str = "") -> Transfer:
    """Move money between two accounts, once, safely."""
    if amount <= 0:
        raise LedgerError("amount must be positive")
    if amount > MAX_AMOUNT:
        raise LedgerError(f"amount exceeds the maximum of {MAX_AMOUNT} minor units")
    if from_id == to_id:
        raise LedgerError("from and to accounts must differ")

    req = _request_hash("transfer", from_id, to_id, amount)
    existing = _existing_transfer(db, idempotency_key, req)
    if existing is not None:
        return existing

    def once():
        with _mutex_for(db, from_id, to_id):
            existing = _existing_transfer(db, idempotency_key, req)  # re-check inside lock
            if existing is not None:
                return existing
            locked = _lock_accounts(db, from_id, to_id)
            from_acct, to_acct = locked[from_id], locked[to_id]
            _check_currency(from_acct, to_acct)
            if not from_acct.is_system and get_balance(db, from_id) < amount:
                raise InsufficientFunds("balance too low")
            return _record_and_commit(db, idempotency_key, req, lambda: _record_transfer(
                db, from_acct, to_acct, amount, idempotency_key, req, "posted", description))

    return _with_retry(db, once)


def hold(db: Session, from_id: str, to_id: str, amount: int,
         idempotency_key: str, description: str = "",
         ttl_seconds: int | None = None) -> Transfer:
    """Reserve `amount` from `from_id` for payee `to_id` (authorize).

    ttl_seconds defaults to HOLD_TTL_SECONDS; 0 or negative creates a hold that
    is already expired, which is what the expiry-race tests use.
    """
    if amount <= 0:
        raise LedgerError("amount must be positive")
    if amount > MAX_AMOUNT:
        raise LedgerError(f"amount exceeds the maximum of {MAX_AMOUNT} minor units")
    if from_id == to_id:
        raise LedgerError("from and to accounts must differ")

    ttl = HOLD_TTL_SECONDS if ttl_seconds is None else int(ttl_seconds)
    expires_at = utcnow_naive() + timedelta(seconds=ttl)

    req = _request_hash("hold", from_id, to_id, amount)
    existing = _existing_transfer(db, idempotency_key, req)
    if existing is not None:
        return existing

    def once():
        with _mutex_for(db, from_id, to_id):
            existing = _existing_transfer(db, idempotency_key, req)
            if existing is not None:
                return existing
            locked = _lock_accounts(db, from_id, to_id)
            src, payee = locked[from_id], locked[to_id]
            _check_currency(src, payee)
            if not src.is_system and get_balance(db, from_id) < amount:
                raise InsufficientFunds("balance too low")
            hold_acct = _hold_account(db, src.currency)
            return _record_and_commit(db, idempotency_key, req, lambda: _record_transfer(
                db, src, payee, amount, idempotency_key, req, "held", description,
                entry_accounts=(src, hold_acct), expires_at=expires_at))

    return _with_retry(db, once)


def _load_hold_for_update(db: Session, hold_id: str) -> Transfer:
    """Lock the hold row AND refresh it from the database.

    populate_existing matters: without it SQLAlchemy hands back the copy already
    in the session's identity map, which may say "held" even though another
    transaction captured or voided it in the meantime. That stale read let
    concurrent captures settle the same hold twice (found by the capture-vs-void
    scenario: 22 of 24 settlements "won" and the payee was credited 11 times).
    """
    t = db.execute(
        select(Transfer).where(Transfer.id == hold_id).with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if t is None:
        raise HoldNotFound(f"unknown hold: {hold_id}")
    return t


def capture(db: Session, hold_id: str, amount: int, idempotency_key: str) -> Transfer:
    """Charge a held amount to the payee (once). Any remainder auto-releases
    to the source in the same transaction.

    The settlement is claimed with a conditional UPDATE (held -> captured), so
    a capture racing a void, an expiry sweep or another capture cannot both win.
    """
    if amount <= 0:
        raise LedgerError("amount must be positive")

    req = _request_hash("capture", hold_id, amount)
    existing = _existing_transfer(db, idempotency_key, req)
    if existing is not None:
        return existing

    probe = db.get(Transfer, hold_id)
    if probe is None:
        raise HoldNotFound(f"unknown hold: {hold_id}")

    def once():
        with _mutex_for(db, probe.from_account_id, probe.to_account_id):
            existing = _existing_transfer(db, idempotency_key, req)
            if existing is not None:
                return existing
            hold_t = _load_hold_for_update(db, hold_id)
            if hold_t.status != "held":
                raise HoldConflict(f"hold is already {hold_t.status}")
            if _is_expired(hold_t):
                raise HoldExpired("hold has expired")
            if amount > hold_t.amount:
                raise LedgerError(f"capture {amount} exceeds held {hold_t.amount}")
            locked = _lock_accounts(db, hold_t.from_account_id, hold_t.to_account_id)
            src, payee = locked[hold_t.from_account_id], locked[hold_t.to_account_id]
            hold_acct = _hold_account(db, src.currency)
            if _claim_hold(db, hold_id, "held", "captured") != 1:
                db.rollback()
                raise HoldConflict("hold was settled by another request")

            def record():
                cap = _record_transfer(db, hold_acct, payee, amount, idempotency_key, req,
                                       "captured", f"capture of hold {hold_id[:8]}",
                                       hold_id=hold_t.id)
                remainder = hold_t.amount - amount
                if remainder:
                    _record_transfer(db, hold_acct, src, remainder,
                                     f"release:{idempotency_key}",
                                     _request_hash("release", hold_id, idempotency_key),
                                     "released", "auto-release of uncaptured remainder",
                                     hold_id=hold_t.id)
                _append_audit(db, "hold.captured", {"hold_id": hold_t.id, "captured": amount,
                                                    "released": remainder})
                return cap

            return _record_and_commit(db, idempotency_key, req, record)

    return _with_retry(db, once)


def void(db: Session, hold_id: str, idempotency_key: str) -> Transfer:
    """Release the full held amount back to the source (cancel authorization)."""
    req = _request_hash("void", hold_id)
    existing = _existing_transfer(db, idempotency_key, req)
    if existing is not None:
        return existing

    probe = db.get(Transfer, hold_id)
    if probe is None:
        raise HoldNotFound(f"unknown hold: {hold_id}")

    def once():
        with _mutex_for(db, probe.from_account_id, probe.to_account_id):
            existing = _existing_transfer(db, idempotency_key, req)
            if existing is not None:
                return existing
            hold_t = _load_hold_for_update(db, hold_id)
            if hold_t.status != "held":
                raise HoldConflict(f"hold is already {hold_t.status}")
            locked = _lock_accounts(db, hold_t.from_account_id, hold_t.to_account_id)
            src = locked[hold_t.from_account_id]
            hold_acct = _hold_account(db, src.currency)
            if _claim_hold(db, hold_id, "held", "voided") != 1:
                db.rollback()
                raise HoldConflict("hold was settled by another request")

            def record():
                rel = _record_transfer(db, hold_acct, src, hold_t.amount, idempotency_key, req,
                                       "released", f"void of hold {hold_id[:8]}",
                                       hold_id=hold_t.id)
                _append_audit(db, "hold.voided", {"hold_id": hold_t.id,
                                                  "released": hold_t.amount})
                return rel

            return _record_and_commit(db, idempotency_key, req, record)

    return _with_retry(db, once)


def expire_due_holds(db: Session, limit: int = 100) -> int:
    """Release every hold whose TTL has passed. Returns how many were released.

    Safe to run from several processes at once: each hold is claimed with a
    conditional UPDATE, so the sweeper and a capture can race without both
    winning. Nothing is written until the claim succeeds.
    """
    now = utcnow_naive()
    ids = db.execute(
        select(Transfer.id)
        .where(Transfer.status == "held", Transfer.expires_at.is_not(None),
               Transfer.expires_at <= now)
        .order_by(Transfer.expires_at)
        .limit(limit)
    ).scalars().all()

    released = 0
    for hold_id in ids:
        def once(hold_id: str = hold_id) -> bool:
            hold_t = _load_hold_for_update(db, hold_id)
            if hold_t.status != "held" or not _is_expired(hold_t):
                db.rollback()
                return False
            locked = _lock_accounts(db, hold_t.from_account_id, hold_t.to_account_id)
            src = locked[hold_t.from_account_id]
            hold_acct = _hold_account(db, src.currency)
            if _claim_hold(db, hold_id, "held", "expired") != 1:
                db.rollback()
                return False
            _record_transfer(db, hold_acct, src, hold_t.amount, f"expire:{hold_id}",
                             _request_hash("expire", hold_id), "released",
                             "hold expired", hold_id=hold_id)
            _append_audit(db, "hold.expired", {"hold_id": hold_id,
                                               "released": hold_t.amount})
            db.commit()
            return True

        try:
            if _with_retry(db, once):
                released += 1
        except LedgerError:
            db.rollback()
    return released


def verify_audit_chain(db: Session) -> bool:
    """Recompute the whole chain; any tampering with a past row breaks it."""
    prev = GENESIS_HASH
    for row in db.execute(select(AuditLog).order_by(AuditLog.seq)).scalars():
        if (row.hash_version or 1) >= 2:
            expect = _audit_hash(prev, row.event_type, row.payload, row.actor_id,
                                 row.auth_method or "system", row.request_id)
        else:
            expect = hashlib.sha256(f"{prev}|{row.event_type}|{row.payload}".encode()).hexdigest()
        if row.prev_hash != prev or row.hash != expect:
            return False
        prev = row.hash
    return True


class _NullLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def reverse(db: Session, transfer_id: str, idempotency_key: str,
            description: str = "") -> Transfer:
    """Undo a posted transfer with a compensating transfer. Never deletes.

    The reversal moves the money back (to -> from) and points at the original
    through reverses_transfer_id, which is unique: a transfer can be reversed
    once, and a reversal cannot be reversed (you post a new transfer instead).
    """
    req = _request_hash("reverse", transfer_id)
    existing = _existing_transfer(db, idempotency_key, req)
    if existing is not None:
        return existing

    original = db.get(Transfer, transfer_id)
    if original is None:
        raise TransferNotFound(f"unknown transfer: {transfer_id}")
    if original.status != "posted":
        raise ReversalConflict(f"only posted transfers can be reversed, not {original.status}")
    if original.reverses_transfer_id:
        raise ReversalConflict("a reversal cannot itself be reversed")
    done = db.execute(select(Transfer.id).where(
        Transfer.reverses_transfer_id == transfer_id)).scalar_one_or_none()
    if done is not None:
        raise ReversalConflict(f"transfer {transfer_id} was already reversed by {done}")

    from_id, to_id = original.from_account_id, original.to_account_id

    def once():
        with _mutex_for(db, from_id, to_id):
            existing = _existing_transfer(db, idempotency_key, req)
            if existing is not None:
                return existing
            locked = _lock_accounts(db, from_id, to_id)
            src, dst = locked[from_id], locked[to_id]  # src pays the money back
            try:
                return _record_and_commit(db, idempotency_key, req, lambda: _record_transfer(
                    db, dst, src, int(original.amount), idempotency_key, req, "posted",
                    description or f"Reversal of {transfer_id}",
                    reverses_transfer_id=transfer_id))
            except IntegrityError as exc:
                db.rollback()
                raise ReversalConflict(
                    f"transfer {transfer_id} was already reversed") from exc

    return _with_retry(db, once)


def reconcile(db: Session) -> dict:
    """Recompute everything from the entries and compare with the caches.

    Catches the failures that matter: a cached balance that drifted, a transfer
    that does not have exactly two legs, entries that do not sum to zero, a
    non-system account below zero, and held money that does not match the HOLD
    accounts. Run it from /admin/reconcile, the CLI, or a cron.
    """
    rows = db.execute(
        select(Account.id, Account.name, Account.is_system, Account.cached_balance_minor,
               func.coalesce(func.sum(Entry.amount), 0))
        .outerjoin(Entry, Entry.account_id == Account.id)
        .group_by(Account.id, Account.name, Account.is_system, Account.cached_balance_minor)
    ).all()
    mismatches = []
    negative = []
    total = 0
    for acct_id, name, is_system, cached, computed in rows:
        computed = int(computed)
        total += computed
        if int(cached) != computed:
            mismatches.append({"account_id": acct_id, "name": name,
                               "cached": int(cached), "computed": computed})
        if not is_system and computed < 0:
            negative.append({"account_id": acct_id, "name": name, "balance": computed})

    odd_legs = int(db.execute(
        select(func.count()).select_from(
            select(Transfer.id).outerjoin(Entry, Entry.transfer_id == Transfer.id)
            .group_by(Transfer.id).having(func.count(Entry.id) != 2).subquery()
        )
    ).scalar_one())

    held_total = int(db.execute(
        select(func.coalesce(func.sum(Transfer.amount), 0))
        .where(Transfer.status == "held")).scalar_one())
    # Only the HOLD clearing accounts, not every system account: the Mint is
    # system too and is expected to run negative as it issues money.
    hold_accounts = int(db.execute(
        select(func.coalesce(func.sum(Entry.amount), 0)).join(
            Account, Entry.account_id == Account.id)
        .where(Account.is_system.is_(True), Account.name.like("HOLD:%"))
    ).scalar_one())

    invariants = {
        "entries_sum_zero": total == 0,
        "no_negative_non_system_balance": not negative,
        "every_transfer_has_two_legs": odd_legs == 0,
        "held_matches_hold_accounts": held_total == hold_accounts,
        "cached_balances_match_entries": not mismatches,
        "audit_chain_valid": verify_audit_chain(db),
    }
    return {
        "checked_accounts": len(rows),
        "cached_balance_mismatches": mismatches,
        "negative_accounts": negative,
        "transfers_with_wrong_leg_count": odd_legs,
        "entries_total_minor": total,
        "held_total_minor": held_total,
        "hold_accounts_minor": hold_accounts,
        "invariants": invariants,
        "ok": all(invariants.values()),
    }


# --------------------------------------------------------------------------
# Read side: listing, history, statements, metrics. Kept next to the write
# side on purpose - an interviewer asking "how do you know the balance is
# right?" should find the answer in one file.
# --------------------------------------------------------------------------

def balances(db: Session, account_ids: list[str] | None = None) -> dict[str, int]:
    """All balances in one grouped query (no N+1)."""
    stmt = select(Entry.account_id, func.sum(Entry.amount)).group_by(Entry.account_id)
    if account_ids is not None:
        if not account_ids:
            return {}
        stmt = stmt.where(Entry.account_id.in_(account_ids))
    return {aid: int(total or 0) for aid, total in db.execute(stmt)}


def list_accounts(db: Session, limit: int = 50, offset: int = 0,
                  owner_id: str | None = None) -> tuple[list[Account], int]:
    """owner_id narrows the list to one principal's accounts (customers)."""
    where = [Account.owner_id == owner_id] if owner_id is not None else []
    total = db.execute(select(func.count(Account.id)).where(*where)).scalar_one()
    rows = db.execute(
        select(Account).where(*where)
        .order_by(Account.created_at, Account.id).limit(limit).offset(offset)
    ).scalars().all()
    return list(rows), int(total)


def list_transfers(db: Session, limit: int = 50, offset: int = 0,
                   account_id: str | None = None, status: str | None = None,
                   visible_account_ids: list[str] | None = None) -> tuple[list[Transfer], int]:
    conditions = []
    if visible_account_ids is not None:
        conditions.append(Transfer.from_account_id.in_(visible_account_ids)
                          | Transfer.to_account_id.in_(visible_account_ids))
    if account_id:
        conditions.append((Transfer.from_account_id == account_id) | (Transfer.to_account_id == account_id))
    if status:
        conditions.append(Transfer.status == status)
    count_stmt = select(func.count(Transfer.id))
    rows_stmt = select(Transfer).order_by(Transfer.created_at.desc(), Transfer.id.desc())
    for c in conditions:
        count_stmt = count_stmt.where(c)
        rows_stmt = rows_stmt.where(c)
    total = db.execute(count_stmt).scalar_one()
    rows = db.execute(rows_stmt.limit(limit).offset(offset)).scalars().all()
    return list(rows), int(total)


def encode_cursor(created_at: datetime, entry_id: str) -> str:
    raw = f"{created_at.isoformat()}|{entry_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    padded = cursor + "=" * (-len(cursor) % 4)
    raw = base64.urlsafe_b64decode(padded.encode()).decode()
    created, _, entry_id = raw.partition("|")
    return datetime.fromisoformat(created), entry_id


def history(db: Session, account_id: str, limit: int = 50, offset: int = 0,
            cursor: str | None = None, date_from: datetime | None = None,
            date_to: datetime | None = None, status: str | None = None,
            direction: str | None = None) -> tuple[list[dict], int, str | None]:
    """Entries of one account, newest first, each with the balance after it.

    Two ways to page: offset (simple, drifts if rows are inserted while you
    page) and cursor (keyset on (created_at, id), stable under inserts). The
    cursor is opaque; the next one comes back as `next_cursor`.
    """
    conditions = [Entry.account_id == account_id]
    if date_from is not None:
        conditions.append(Entry.created_at >= date_from)
    if date_to is not None:
        conditions.append(Entry.created_at <= date_to)
    if direction == "in":
        conditions.append(Entry.amount > 0)
    elif direction == "out":
        conditions.append(Entry.amount < 0)
    total = db.execute(
        select(func.count(Entry.id)).where(*conditions)
    ).scalar_one()
    running = select(
        Entry.id.label("entry_id"),
        Entry.created_at.label("created_at"),
        Entry.amount.label("amount"),
        Entry.transfer_id.label("transfer_id"),
        func.sum(Entry.amount).over(
            order_by=(Entry.created_at, Entry.id)
        ).label("running_balance"),
    ).where(Entry.account_id == account_id).subquery()
    stmt = (
        select(running, Transfer.status, Transfer.description,
               Transfer.from_account_id, Transfer.to_account_id)
        .join(Transfer, running.c.transfer_id == Transfer.id)
    )
    # Filters on the outer query must reference the subquery, not the entries
    # table: naming Entry here would add a second, unjoined copy of it.
    if date_from is not None:
        stmt = stmt.where(running.c.created_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(running.c.created_at <= date_to)
    if direction == "in":
        stmt = stmt.where(running.c.amount > 0)
    elif direction == "out":
        stmt = stmt.where(running.c.amount < 0)
    if status:
        stmt = stmt.where(Transfer.status == status)
    if cursor:
        after_created, after_id = decode_cursor(cursor)
        stmt = stmt.where(
            (running.c.created_at < after_created)
            | ((running.c.created_at == after_created) & (running.c.entry_id < after_id))
        )
    stmt = stmt.order_by(running.c.created_at.desc(), running.c.entry_id.desc())
    # Always read one extra row: that is how we know whether a next page exists,
    # for the first page (offset based) as well as for cursor pages.
    stmt = stmt.limit(limit + 1).offset(offset if not cursor else 0)
    items = []
    rows = list(db.execute(stmt))
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]._mapping
        next_cursor = encode_cursor(last["created_at"], last["entry_id"])
    for row in rows:
        m = row._mapping
        direction = "in" if m["amount"] > 0 else "out"
        counterparty = m["from_account_id"] if direction == "in" else m["to_account_id"]
        items.append({
            "entry_id": m["entry_id"],
            "created_at": m["created_at"],
            "amount": int(m["amount"]),
            "direction": direction,
            "counterparty_id": counterparty,
            "transfer_id": m["transfer_id"],
            "status": m["status"],
            "description": m["description"],
            "running_balance": int(m["running_balance"]),
        })
    return items, int(total), next_cursor


def statement(db: Session, account_id: str) -> list[dict]:
    """Full ledger statement, oldest first, with a running balance."""
    running = select(
        Entry.id.label("entry_id"),
        Entry.created_at.label("created_at"),
        Entry.amount.label("amount"),
        Entry.transfer_id.label("transfer_id"),
        func.sum(Entry.amount).over(order_by=(Entry.created_at, Entry.id)).label("running_balance"),
    ).where(Entry.account_id == account_id).subquery()
    stmt = (
        select(running, Transfer.status, Transfer.description)
        .join(Transfer, running.c.transfer_id == Transfer.id)
        .order_by(running.c.created_at, running.c.entry_id)
    )
    return [
        {
            "entry_id": r._mapping["entry_id"],
            "created_at": r._mapping["created_at"],
            "amount": int(r._mapping["amount"]),
            "running_balance": int(r._mapping["running_balance"]),
            "transfer_id": r._mapping["transfer_id"],
            "status": r._mapping["status"],
            "description": r._mapping["description"],
        }
        for r in db.execute(stmt)
    ]


def audit_events(db: Session, limit: int = 50, offset: int = 0) -> tuple[list[AuditLog], int]:
    total = db.execute(select(func.count(AuditLog.seq))).scalar_one()
    rows = db.execute(
        select(AuditLog).order_by(AuditLog.seq.desc()).limit(limit).offset(offset)
    ).scalars().all()
    return list(rows), int(total)


def metrics(db: Session) -> dict:
    by_status = {s: int(c) for s, c in db.execute(
        select(Transfer.status, func.count()).group_by(Transfer.status)
    )}
    posted_volume = db.execute(
        select(func.coalesce(func.sum(Transfer.amount), 0))
        .where(Transfer.status.in_(("posted", "captured")))
    ).scalar_one()
    held_volume = db.execute(
        select(func.coalesce(func.sum(Transfer.amount), 0)).where(Transfer.status == "held")
    ).scalar_one()
    return {
        "accounts": int(db.execute(select(func.count(Account.id))).scalar_one()),
        "transfers": int(sum(by_status.values())),
        "transfers_by_status": by_status,
        "settled_volume_minor": int(posted_volume),
        "held_volume_minor": int(held_volume),
        "audit_events": int(db.execute(select(func.count(AuditLog.seq))).scalar_one()),
        "audit_chain_valid": verify_audit_chain(db),
        "lock_retries": RETRY_STATS["lock_retries"],
        "deadlock_retries": RETRY_STATS["deadlock_retries"],
        "idempotent_replays": REPLAY_STATS["idempotent_replays"],
        "holds_expired": by_status.get("expired", 0),
        "holds_pending": by_status.get("held", 0),
        "system_balance_minor": int(db.execute(
            select(func.coalesce(func.sum(Entry.amount), 0))
        ).scalar_one()),
    }


def tamper_audit_row(db: Session, seq: int | None = None) -> int:
    """DEMO ONLY: rewrite one audit row so the chain check fails. Proves the
    hash chain is not decorative. Never expose this in a real deployment."""
    stmt = select(AuditLog).order_by(AuditLog.seq)
    rows = list(db.execute(stmt).scalars())
    if not rows:
        raise LedgerError("audit log is empty")
    row = rows[-1] if seq is None else next((r for r in rows if r.seq == seq), None)
    if row is None:
        raise LedgerError(f"no audit row {seq}")
    from .integrity import tamper_with_guards_off

    def work():
        row.payload = row.payload.replace('"amount": ', '"amount": 9', 1) \
            if '"amount": ' in row.payload else row.payload[:-2] + ', "tampered": true}'

    # The trigger blocks this, on purpose. A demo of "someone edited the log"
    # means someone with database access, and such a person can drop a trigger:
    # that is exactly why the chain exists.
    tamper_with_guards_off(db, work)
    return int(row.seq)


def transfer_detail(db: Session, transfer_id: str) -> tuple[Transfer, list[dict]]:
    """One transfer with both of its legs, so a UI can show the double entry."""
    t = db.get(Transfer, transfer_id)
    if t is None:
        raise TransferNotFound(f"unknown transfer: {transfer_id}")
    rows = db.execute(
        select(Entry, Account.name)
        .join(Account, Entry.account_id == Account.id)
        .where(Entry.transfer_id == transfer_id)
        .order_by(Entry.amount)
    ).all()
    legs = [
        {"entry_id": e.id, "account_id": e.account_id, "account_name": name,
         "amount": int(e.amount)}
        for e, name in rows
    ]
    return t, legs
