"""Ledgerline data model.

Money is stored as INTEGER minor units (paise/cents), never floats.
Every money movement is a Transfer with exactly two Entries (double-entry):
one account is debited (negative), the other credited (positive).
The sum of all entries in the system is always zero.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import relationship

from .db import Base

# A typo guard, not a business limit: Rs 10 billion in paise.
MAX_AMOUNT = 1_000_000_000_000
TRANSFER_STATUSES = ("posted", "held", "captured", "released", "voided", "expired", "reversed")


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow():
    return datetime.now(timezone.utc)


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        # One HOLD clearing account per currency, enforced by the database.
        # Two processes both finding it missing used to create two of them
        # (found by the multi-process load test); the partial index makes the
        # second insert fail instead, and _hold_account reads the winner back.
        Index("uq_accounts_system_name_currency", "name", "currency", unique=True,
              sqlite_where=text("is_system = 1"), postgresql_where=text("is_system")),
    )

    id = Column(String(32), primary_key=True, default=new_id)
    name = Column(String(120), nullable=False)
    currency = Column(String(3), nullable=False, default="INR")
    # System accounts (e.g. the per-currency HOLD clearing account) may go negative.
    is_system = Column(Boolean, nullable=False, default=False)
    # NULL for system accounts (the HOLD clearing account, the Mint). A
    # customer may only see and move money out of accounts they own.
    owner_id = Column(String(32), ForeignKey("users.id"), nullable=True, index=True)
    # Cache of SUM(entries.amount), maintained on the write path so reads and
    # reconciliation can compare it against the entries. Entries remain the
    # source of truth; this column is allowed to be wrong and is checked.
    cached_balance_minor = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=utcnow, nullable=False)

    entries = relationship("Entry", back_populates="account")


class Transfer(Base):
    __tablename__ = "transfers"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_transfers_amount_positive"),
        CheckConstraint(f"amount <= {MAX_AMOUNT}", name="ck_transfers_amount_max"),
        CheckConstraint(
            "status IN ('posted', 'held', 'captured', 'released', 'voided', 'expired', 'reversed')",
            name="ck_transfers_status_valid"),
        Index("ix_transfers_created_at", "created_at"),
        Index("ix_transfers_status_expires", "status", "expires_at"),
        Index("uq_transfers_reverses", "reverses_transfer_id", unique=True),
    )

    id = Column(String(32), primary_key=True, default=new_id)
    # Not unique on its own: the same key is allowed for two different
    # principals. Uniqueness lives on idempotency_keys (principal_id, key).
    idempotency_key = Column(String(160), nullable=False, index=True)
    from_account_id = Column(String(32), ForeignKey("accounts.id"), nullable=False)
    to_account_id = Column(String(32), ForeignKey("accounts.id"), nullable=False)
    amount = Column(Integer, nullable=False)  # minor units, always positive
    # posted | held | captured | released | voided
    status = Column(String(16), nullable=False, default="posted")
    description = Column(String(280), default="")
    # capture/release/void transfers point back to the hold they settle
    hold_id = Column(String(32), ForeignKey("transfers.id"), nullable=True, index=True)
    # holds only: when the authorisation expires. NULL on plain transfers.
    expires_at = Column(DateTime, nullable=True)
    # set on the compensating transfer that reverses an earlier one
    reverses_transfer_id = Column(String(32), ForeignKey("transfers.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    entries = relationship("Entry", back_populates="transfer")


class Entry(Base):
    __tablename__ = "entries"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="ck_entries_amount_nonzero"),
        Index("ix_entries_account_created", "account_id", "created_at"),
    )

    id = Column(String(32), primary_key=True, default=new_id)
    transfer_id = Column(String(32), ForeignKey("transfers.id"), nullable=False, index=True)
    account_id = Column(String(32), ForeignKey("accounts.id"), nullable=False, index=True)
    amount = Column(Integer, nullable=False)  # signed: credit +, debit -
    created_at = Column(DateTime, default=utcnow, nullable=False)

    transfer = relationship("Transfer", back_populates="entries")
    account = relationship("Account", back_populates="entries")


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"

    # Scoped to the caller: two customers may both use "order-42" without
    # colliding, and neither can replay the other's response by guessing a key.
    principal_id = Column(String(40), primary_key=True, default="system")
    key = Column(String(160), primary_key=True)
    request_hash = Column(String(64), nullable=False)
    transfer_id = Column(String(32), ForeignKey("transfers.id"), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_log"

    seq = Column(Integer, primary_key=True, autoincrement=True)
    event_type = Column(String(64), nullable=False)
    payload = Column(Text, nullable=False)  # JSON string
    prev_hash = Column(String(64), nullable=False)
    hash = Column(String(64), nullable=False, unique=True)
    # Who did it, and how they proved it. v1 rows (written before auth existed)
    # hash prev|event|payload; v2 also covers the actor fields, so a row's
    # actor cannot be edited without breaking the chain.
    actor_id = Column(String(32), nullable=True)
    actor_role = Column(String(20), nullable=True)
    auth_method = Column(String(20), nullable=False, default="system")
    request_id = Column(String(64), nullable=True)
    hash_version = Column(Integer, nullable=False, default=2)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class User(Base):
    __tablename__ = "users"

    id = Column(String(32), primary_key=True, default=new_id)
    email = Column(String(200), nullable=False, unique=True, index=True)
    password_hash = Column(String(255), nullable=False)  # argon2id
    role = Column(String(20), nullable=False, default="customer")  # admin | customer | auditor
    is_active = Column(Boolean, nullable=False, default=True)
    failed_logins = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime, nullable=True)
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index("ix_refresh_tokens_family", "family_id"),
    )

    id = Column(String(32), primary_key=True, default=new_id)
    user_id = Column(String(32), ForeignKey("users.id"), nullable=False, index=True)
    family_id = Column(String(32), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    # set when the token is rotated or the session is revoked
    revoked_at = Column(DateTime, nullable=True)
    replaced_by = Column(String(32), nullable=True)
    expires_at = Column(DateTime, nullable=False)
    user_agent = Column(String(200), nullable=False, default="")
    created_at = Column(DateTime, default=utcnow, nullable=False)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id = Column(String(32), primary_key=True, default=new_id)
    user_id = Column(String(32), ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String(80), nullable=False, default="")
    prefix = Column(String(16), nullable=False, index=True)
    key_hash = Column(String(64), nullable=False, unique=True)
    scopes = Column(String(120), nullable=False, default="read")
    revoked_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
