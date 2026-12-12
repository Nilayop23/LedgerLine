"""Seed a demo database: three logins (admin, customer, auditor) plus accounts,
transfers and holds. Idempotent, so running it twice adds nothing.

    python3 scripts/seed_demo.py

The demo password comes from DEMO_PASSWORD (fallback is demo-only). Use it for
a local walkthrough, never against a production database.
"""
import os
import sys

os.environ.setdefault("DEMO_MODE", "1")

from app import demo  # noqa: E402
from app.db import SessionLocal  # noqa: E402


def main() -> int:
    if os.environ.get("DEMO_MODE") == "0":
        print("DEMO_MODE is off: refusing to seed a non-demo database", file=sys.stderr)
        return 1
    db = SessionLocal()
    try:
        created = demo.seed(db)
    finally:
        db.close()
    print("seeded:", created)
    print(f"logins: {', '.join(e for e, _ in demo.DEMO_USERS)}")
    print(f"password: from ${demo.DEMO_PASSWORD_ENV} (fallback used only in demo mode)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
