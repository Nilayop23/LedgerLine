"""Admin CLI.

  python3 -m app.cli create-admin --email ops@example.com     # password from $ADMIN_PASSWORD
  python3 -m app.cli create-user  --email audit@example.com --role auditor
  python3 -m app.cli list-users

The password never comes from argv (argv is visible in `ps` to every user on
the box): it comes from an environment variable, or an interactive prompt when
there is a terminal. Nothing is hardcoded, and there is no default.
"""
import argparse
import getpass
import json
import os
import sys

from sqlalchemy import select

from . import auth
from .db import SessionLocal
from .models import User


def _password(env_name: str) -> str:
    pw = os.environ.get(env_name, "")
    if pw:
        return pw
    if not sys.stdin.isatty():
        raise SystemExit(f"set {env_name} (or run interactively) - refusing to guess a password")
    first = getpass.getpass("password: ")
    if first != getpass.getpass("repeat: "):
        raise SystemExit("passwords did not match")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli", description="Ledgerline admin CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_admin = sub.add_parser("create-admin", help="create an admin user")
    p_admin.add_argument("--email", required=True)
    p_admin.add_argument("--password-env", default="ADMIN_PASSWORD")

    p_user = sub.add_parser("create-user", help="create a customer or auditor")
    p_user.add_argument("--email", required=True)
    p_user.add_argument("--role", default="customer", choices=["customer", "auditor", "admin"])
    p_user.add_argument("--password-env", default="USER_PASSWORD")

    sub.add_parser("list-users", help="show users (no password material)")
    sub.add_parser("reconcile", help="recompute balances from entries and compare")

    args = parser.parse_args(argv)
    db = SessionLocal()
    try:
        if args.cmd == "reconcile":
            from . import ledger
            result = ledger.reconcile(db)
            print(json.dumps(result, indent=2))
            return 0 if result["ok"] else 1
        if args.cmd == "list-users":
            rows = db.execute(select(User).order_by(User.created_at)).scalars().all()
            for u in rows:
                state = "active" if u.is_active else "disabled"
                print(f"{u.id}  {u.email:32}  {u.role:9}  {state}")
            return 0
        role = "admin" if args.cmd == "create-admin" else args.role
        password = _password(args.password_env)
        user = auth.create_user(db, args.email, password, role)
        print(f"created {user.role} {user.email} ({user.id})")
        return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
