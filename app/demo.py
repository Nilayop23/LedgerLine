"""Demo data for the UI. Everything here is idempotent: running it twice adds
nothing. Enabled by default so `docker compose up` lands on a populated
dashboard; set DEMO_MODE=0 to switch the demo endpoints off.
"""
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth, ledger
from .models import Account, Transfer, User

SEED_ACCOUNTS = [
    ("Mint", "INR", True),
    ("Aarav Sharma", "INR", False),
    ("Meera Iyer", "INR", False),
    ("Kabir Rao", "INR", False),
]

OPENING_BALANCE = 250_000  # minor units (paise) = Rs 2,500

# Demo logins, so the UI has something to sign in with. The password comes from
# DEMO_PASSWORD; the fallback is demo-only and never used outside DEMO_MODE.
DEMO_PASSWORD_ENV = "DEMO_PASSWORD"
DEMO_PASSWORD_FALLBACK = "demo-password-123"
DEMO_USERS = [
    ("admin@ledgerline.local", "admin"),
    ("customer@ledgerline.local", "customer"),
    ("auditor@ledgerline.local", "auditor"),
]


def demo_password() -> str:
    return os.environ.get(DEMO_PASSWORD_ENV) or DEMO_PASSWORD_FALLBACK


def _seed_users(db: Session) -> tuple[int, User | None]:
    """Create the three demo logins once. Returns (created, customer)."""
    created = 0
    customer = None
    for email, role in DEMO_USERS:
        user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if user is None:
            user = auth.create_user(db, email, demo_password(), role)
            created += 1
        if role == "customer":
            customer = user
    return created, customer


def _account(db: Session, name: str, currency: str = "INR", is_system: bool = False) -> Account:
    acct = db.execute(
        select(Account).where(Account.name == name, Account.currency == currency)
    ).scalar_one_or_none()
    if acct is None:
        acct = Account(name=name, currency=currency, is_system=is_system)
        db.add(acct)
        db.commit()
    return acct


def _exists(db: Session, key: str) -> bool:
    return db.execute(
        select(Transfer.id).where(Transfer.idempotency_key == key)
    ).first() is not None


def seed(db: Session) -> dict:
    created = {"users": 0, "accounts": 0, "transfers": 0, "holds": 0, "captures": 0}
    created["users"], customer = _seed_users(db)
    before = db.execute(select(Account.id)).all()
    accounts = {name: _account(db, name, cur, sysacc) for name, cur, sysacc in SEED_ACCOUNTS}
    after = db.execute(select(Account.id)).all()
    created["accounts"] = len(after) - len(before)

    mint = accounts["Mint"]
    people = [accounts[n] for n, _, sysacc in SEED_ACCOUNTS if not sysacc]
    # The people own their accounts; Mint stays a system account with no owner.
    if customer is not None:
        for person in people:
            if person.owner_id != customer.id:
                person.owner_id = customer.id
        db.commit()

    for person in people:
        key = f"seed:fund:{person.id}"
        if not _exists(db, key):
            ledger.post_transfer(db, mint.id, person.id, OPENING_BALANCE, key, "Opening balance")
            created["transfers"] += 1

    aarav, meera, kabir = people
    plan = [
        (aarav, meera, 45_000, "seed:pay:1", "Dinner split"),
        (meera, kabir, 120_000, "seed:pay:2", "Rent share"),
        (kabir, aarav, 22_500, "seed:pay:3", "Cab refund"),
        (aarav, kabir, 8_000, "seed:pay:4", "Coffee run"),
        (meera, aarav, 60_000, "seed:pay:5", "Project advance"),
    ]
    for src, dst, amount, key, note in plan:
        if not _exists(db, key):
            ledger.post_transfer(db, src.id, dst.id, amount, key, note)
            created["transfers"] += 1

    if not _exists(db, "seed:hold:1"):
        hold = ledger.hold(db, aarav.id, meera.id, 50_000, "seed:hold:1", "Hotel pre-auth")
        created["holds"] += 1
        ledger.capture(db, hold.id, 35_000, "seed:capture:1")
        created["captures"] += 1

    if not _exists(db, "seed:hold:2"):
        ledger.hold(db, kabir.id, aarav.id, 30_000, "seed:hold:2", "Cab pre-auth")
        created["holds"] += 1

    return created
