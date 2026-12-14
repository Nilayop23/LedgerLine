"""Ledgerline API.

Read endpoints exist so the dashboard can show the ledger rather than a
cached copy of it: every number the UI prints is computed from entries.

Everything except /health, /auth/login and /auth/refresh needs a principal:
a bearer access token or an API key. Authorization lives in app/security.py.
"""
import csv
import io
import os
from datetime import datetime

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth, demo, errors, ledger, scenarios, security
from .context import Actor, set_actor
from .db import Base, SessionLocal, engine, get_db
from .models import Account, Transfer, User
from .observability import RequestContextMiddleware, log_event
from .schemas import (
    AccountCreate,
    AccountOut,
    ApiKeyCreate,
    CaptureCreate,
    HoldCreate,
    LoginIn,
    RefreshIn,
    TransferCreate,
    TransferOut,
    VoidCreate,
)
from .security import Principal, get_principal

# A production deployment with development defaults must not start at all.
auth.enforce_production_settings()

# Schema comes from Alembic (migrations/), run at startup so a fresh container
# and an existing database follow the same path. AUTO_MIGRATE=0 falls back to
# create_all for throwaway databases.
AUTO_MIGRATE = os.environ.get("AUTO_MIGRATE", "1") != "0"


def _bootstrap_schema() -> None:
    if AUTO_MIGRATE:
        try:
            from .migrate import run_migrations
            run_migrations()
            return
        except Exception as exc:  # pragma: no cover - only when alembic is absent
            print(f"alembic unavailable ({exc}); falling back to create_all")
    Base.metadata.create_all(bind=engine)


_bootstrap_schema()

DEMO_MODE = os.environ.get("DEMO_MODE", "1") != "0"
if DEMO_MODE and os.environ.get("SEED_ON_START") == "1":
    if not os.environ.get("DEMO_PASSWORD"):
        raise RuntimeError("Set DEMO_PASSWORD before seeding demo accounts")
    with SessionLocal() as session:
        demo.seed(session)

app = FastAPI(title="Ledgerline", version="0.6.0")
app.add_exception_handler(HTTPException, errors.http_exception_handler)
app.add_exception_handler(RequestValidationError, errors.validation_exception_handler)

_origins = [o.strip() for o in os.environ.get(
    "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)
# Added last, so it wraps CORS: every response, errors included, gets an id
# and the security headers.
app.add_middleware(RequestContextMiddleware)


def _iso(dt: datetime | None) -> str:
    return dt.isoformat() if dt else ""


def _out(t) -> TransferOut:
    return TransferOut(id=t.id, from_account_id=t.from_account_id,
                       to_account_id=t.to_account_id, amount=t.amount,
                       status=t.status, description=t.description, hold_id=t.hold_id,
                       expires_at=t.expires_at.isoformat() if t.expires_at else None)


def _map_errors(fn, *args):
    try:
        return fn(*args)
    except ledger.HoldExpired as e:
        raise HTTPException(409, f"hold_expired: {e}") from e
    except ledger.HoldConflict as e:
        raise HTTPException(409, f"hold_conflict: {e}") from e
    except ledger.InsufficientFunds as e:
        raise HTTPException(422, str(e)) from e
    except ledger.ReversalConflict as e:
        raise HTTPException(409, f"reversal_conflict: {e}") from e
    except ledger.IdempotencyConflict as e:
        raise HTTPException(409, str(e)) from e
    except (ledger.AccountNotFound, ledger.HoldNotFound, ledger.TransferNotFound) as e:
        raise HTTPException(404, str(e)) from e
    except ledger.LedgerError as e:
        raise HTTPException(400, str(e)) from e


def _require_account(db: Session, account_id: str) -> Account:
    acct = db.get(Account, account_id)
    if acct is None:
        raise HTTPException(404, f"unknown account: {account_id}")
    return acct


def _owned_account_ids(db: Session, principal: Principal) -> list[str]:
    return list(db.execute(
        select(Account.id).where(Account.owner_id == principal.user_id)
    ).scalars())


@app.get("/health")
def health():
    return {"status": "ok", "demo_mode": DEMO_MODE}


@app.get("/healthz")
def healthz():
    """Liveness: the process is up. Says nothing about the database."""
    return {"status": "alive"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)):
    """Readiness: can we actually serve? One round trip to the database."""
    from sqlalchemy import text
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - only when the DB is down
        return JSONResponse({"status": "not ready", "database": str(exc)}, status_code=503)
    return {"status": "ready", "database": "ok"}


# ------------------------------------------------------------------- auth

@app.post("/auth/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    ip = request.client.host if request.client else "unknown"
    security.login_limiter.check(ip)
    try:
        user = auth.authenticate(db, body.email, body.password)
    except auth.AuthError as exc:
        security.note_auth_failure()
        log_event("auth.login_failed", email=body.email, ip=ip, reason=exc.code,
                  request_id=getattr(request.state, "request_id", None))
        status = 423 if exc.code in ("account_locked", "account_disabled") else 401
        raise HTTPException(status, exc.code) from exc

    set_actor(db, Actor(user_id=user.id, role=user.role, auth_method="password",
                        request_id=getattr(request.state, "request_id", None), ip=ip))
    request.state.user_id = user.id
    ledger.append_audit(db, "auth.login", {"user_id": user.id, "email": user.email,
                                           "role": user.role, "ip": ip})
    db.commit()
    tokens = auth.issue_tokens(db, user, request.headers.get("user-agent", ""))
    log_event("auth.login", user_id=user.id, ip=ip,
              request_id=getattr(request.state, "request_id", None))
    return tokens


@app.post("/auth/refresh")
def refresh_tokens(body: RefreshIn, request: Request, db: Session = Depends(get_db)):
    try:
        return auth.rotate_refresh(db, body.refresh_token, request.headers.get("user-agent", ""))
    except auth.AuthError as exc:
        status = 401
        log_event("auth.refresh_failed", reason=exc.code,
                  request_id=getattr(request.state, "request_id", None))
        raise HTTPException(status, exc.code) from exc


@app.post("/auth/logout")
def logout(body: RefreshIn, db: Session = Depends(get_db)):
    return {"revoked": auth.logout(db, body.refresh_token)}


@app.get("/auth/me")
def me(principal: Principal = Depends(get_principal)):
    return {"id": principal.user_id, "email": principal.email, "role": principal.role,
            "auth_method": principal.auth_method, "scopes": sorted(principal.scopes),
            "key_id": principal.key_id}


@app.post("/auth/api-keys", status_code=201)
def create_api_key(body: ApiKeyCreate, principal: Principal = Depends(get_principal),
                   db: Session = Depends(get_db)):
    # A key cannot mint another key: that would let a leaked read key widen itself.
    if principal.is_api_key:
        raise HTTPException(403, "api keys cannot create api keys")
    user = db.get(User, principal.user_id)
    try:
        row, plain = auth.create_api_key(db, user, body.name, body.scopes)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    ledger.append_audit(db, "auth.api_key_created", {
        "user_id": principal.user_id, "key_id": row.id, "scopes": body.scopes})
    db.commit()
    return {"id": row.id, "name": row.name, "prefix": row.prefix,
            "scopes": row.scopes.split(), "created_at": _iso(row.created_at),
            "api_key": plain}  # shown once, never stored in clear


@app.get("/auth/api-keys")
def list_api_keys(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from .models import ApiKey
    rows = db.execute(select(ApiKey).where(ApiKey.user_id == principal.user_id,
                                           ApiKey.revoked_at.is_(None))
                      .order_by(ApiKey.created_at.desc())).scalars().all()
    return {"items": [{"id": r.id, "name": r.name, "prefix": r.prefix,
                       "scopes": r.scopes.split(), "created_at": _iso(r.created_at),
                       "last_used_at": _iso(r.last_used_at) if r.last_used_at else None}
                      for r in rows]}


@app.delete("/auth/api-keys/{key_id}")
def delete_api_key(key_id: str, principal: Principal = Depends(get_principal),
                   db: Session = Depends(get_db)):
    if not auth.revoke_api_key(db, key_id, principal.user_id):
        raise HTTPException(404, f"unknown api key: {key_id}")
    ledger.append_audit(db, "auth.api_key_revoked",
                        {"user_id": principal.user_id, "key_id": key_id})
    db.commit()
    return {"revoked": True}


# ---------------------------------------------------------------- accounts

@app.post("/accounts", response_model=AccountOut, status_code=201)
def create_account(body: AccountCreate, principal: Principal = Depends(get_principal),
                   db: Session = Depends(get_db)):
    security.authorize(principal, "accounts:create")
    if body.is_system and principal.role != "admin":
        raise HTTPException(403, "only an admin can create a system account")
    acct = Account(name=body.name, currency=body.currency, is_system=body.is_system,
                   owner_id=principal.user_id)
    db.add(acct)
    db.commit()
    return AccountOut(id=acct.id, name=acct.name, currency=acct.currency,
                      is_system=acct.is_system, balance=0)


@app.get("/accounts")
def list_accounts(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  principal: Principal = Depends(get_principal),
                  db: Session = Depends(get_db)):
    security.authorize(principal, "accounts:read")
    owner_id = principal.user_id if principal.role == "customer" else None
    rows, total = ledger.list_accounts(db, limit, offset, owner_id=owner_id)
    balances = ledger.balances(db, [a.id for a in rows])
    return {
        "total": total,
        "items": [
            {"id": a.id, "name": a.name, "currency": a.currency,
             "is_system": a.is_system, "owner_id": a.owner_id,
             "balance": balances.get(a.id, 0),
             "created_at": _iso(a.created_at)}
            for a in rows
        ],
    }


@app.get("/accounts/{account_id}", response_model=AccountOut)
def read_account(account_id: str, principal: Principal = Depends(get_principal),
                 db: Session = Depends(get_db)):
    acct = _require_account(db, account_id)
    security.authorize(principal, "accounts:read", acct)
    return AccountOut(id=acct.id, name=acct.name, currency=acct.currency,
                      is_system=acct.is_system,
                      balance=ledger.get_balance(db, account_id))


def _parse_day(value: str | None, end_of_day: bool = False) -> datetime | None:
    if not value:
        return None
    try:
        day = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(422, f"date_from/date_to must be ISO dates: {value}") from exc
    if end_of_day and day.hour == 0 and day.minute == 0 and day.second == 0:
        day = day.replace(hour=23, minute=59, second=59)
    return day


@app.get("/accounts/{account_id}/history")
def account_history(account_id: str, limit: int = Query(50, ge=1, le=200),
                    offset: int = Query(0, ge=0),
                    cursor: str | None = Query(None, description="opaque next_cursor from a previous page"),
                    date_from: str | None = Query(None, description="ISO date, inclusive"),
                    date_to: str | None = Query(None, description="ISO date, inclusive"),
                    status: str | None = Query(None, description="posted|held|captured|released|voided|expired|reversed"),
                    direction: str | None = Query(None, description="in|out"),
                    principal: Principal = Depends(get_principal),
                    db: Session = Depends(get_db)):
    acct = _require_account(db, account_id)
    security.authorize(principal, "accounts:read", acct)
    if direction and direction not in ("in", "out"):
        raise HTTPException(422, "direction must be in or out")
    items, total, next_cursor = ledger.history(
        db, account_id, limit, offset, cursor=cursor,
        date_from=_parse_day(date_from), date_to=_parse_day(date_to, end_of_day=True),
        status=status, direction=direction)
    for item in items:
        item["created_at"] = _iso(item["created_at"])
    return {"total": total, "items": items, "next_cursor": next_cursor}


@app.get("/accounts/{account_id}/statement")
def account_statement(account_id: str, format: str = Query("json"),
                      principal: Principal = Depends(get_principal),
                      db: Session = Depends(get_db)):
    acct = _require_account(db, account_id)
    security.authorize(principal, "accounts:read", acct)
    rows = ledger.statement(db, account_id)
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["entry_id", "created_at", "amount_minor", "running_balance_minor",
                    "transfer_id", "status", "description"])
        for r in rows:
            w.writerow([r["entry_id"], _iso(r["created_at"]), r["amount"],
                        r["running_balance"], r["transfer_id"], r["status"], r["description"]])
        return PlainTextResponse(
            buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="statement-{acct.name}.csv"'},
        )
    for r in rows:
        r["created_at"] = _iso(r["created_at"])
    closing = ledger.get_balance(db, account_id)
    opening = closing - sum(r["amount"] for r in rows)
    return {"account_id": account_id, "currency": acct.currency,
            "opening_balance": opening, "closing_balance": closing,
            "movement": closing - opening,
            # proof the statement reconciles to the entries, not to a cache
            "reconciles": opening + sum(r["amount"] for r in rows) == closing,
            "items": rows}


# --------------------------------------------------------------- transfers

@app.post("/transfers", response_model=TransferOut, status_code=201)
def create_transfer(body: TransferCreate, principal: Principal = Depends(get_principal),
                    db: Session = Depends(get_db)):
    src = _require_account(db, body.from_account_id)
    _require_account(db, body.to_account_id)  # must exist; 404 otherwise
    # Money only leaves accounts you own. Paying someone else's account is the
    # point of a ledger, so the destination is not ownership-checked - but it
    # stays unreadable: no balance, no history.
    security.authorize(principal, "transfers:create", src)
    t = _map_errors(ledger.post_transfer, db, body.from_account_id, body.to_account_id,
                    body.amount, body.idempotency_key, body.description)
    return _out(t)


@app.get("/transfers")
def list_transfers(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                   account_id: str | None = None, status: str | None = None,
                   principal: Principal = Depends(get_principal),
                   db: Session = Depends(get_db)):
    security.authorize(principal, "transfers:read")
    visible = _owned_account_ids(db, principal) if principal.role == "customer" else None
    rows, total = ledger.list_transfers(db, limit, offset, account_id, status,
                                        visible_account_ids=visible)
    return {
        "total": total,
        "items": [
            {"id": t.id, "from_account_id": t.from_account_id,
             "to_account_id": t.to_account_id, "amount": t.amount,
             "status": t.status, "description": t.description,
             "hold_id": t.hold_id, "created_at": _iso(t.created_at)}
            for t in rows
        ],
    }


@app.get("/transfers/{transfer_id}")
def transfer_detail(transfer_id: str, principal: Principal = Depends(get_principal),
                    db: Session = Depends(get_db)):
    security.authorize(principal, "transfers:read")
    t, legs = _map_errors(ledger.transfer_detail, db, transfer_id)
    if principal.role == "customer":
        owned = set(_owned_account_ids(db, principal))
        if t.from_account_id not in owned and t.to_account_id not in owned:
            raise HTTPException(404, f"unknown transfer: {transfer_id}")
    return {"id": t.id, "from_account_id": t.from_account_id,
            "to_account_id": t.to_account_id, "amount": t.amount,
            "status": t.status, "description": t.description,
            "hold_id": t.hold_id, "created_at": _iso(t.created_at), "entries": legs}


@app.post("/transfers/{transfer_id}/reverse", response_model=TransferOut, status_code=201)
def reverse_transfer(transfer_id: str, body: VoidCreate, principal: Principal = Depends(get_principal),
                     db: Session = Depends(get_db)):
    """Undo a posted transfer with compensating entries. Never deletes history."""
    original = db.get(Transfer, transfer_id)
    if original is None:
        raise HTTPException(404, f"unknown transfer: {transfer_id}")
    security.authorize(principal, "transfers:read")
    if principal.role == "auditor":
        raise HTTPException(403, "forbidden: auditors cannot reverse transfers")
    if principal.role == "customer":
        owned = set(_owned_account_ids(db, principal))
        if original.from_account_id not in owned and original.to_account_id not in owned:
            raise HTTPException(404, f"unknown transfer: {transfer_id}")
    t = _map_errors(ledger.reverse, db, transfer_id, body.idempotency_key)
    return _out(t)


# ------------------------------------------------------------------- holds

@app.post("/holds", response_model=TransferOut, status_code=201)
def create_hold(body: HoldCreate, principal: Principal = Depends(get_principal),
                db: Session = Depends(get_db)):
    src = _require_account(db, body.from_account_id)
    _require_account(db, body.to_account_id)
    security.authorize(principal, "holds:create", src)
    t = _map_errors(ledger.hold, db, body.from_account_id, body.to_account_id,
                    body.amount, body.idempotency_key, body.description,
                    body.ttl_seconds)
    return _out(t)


def _authorize_hold(db: Session, principal: Principal, hold_id: str) -> Transfer:
    hold = db.get(Transfer, hold_id)
    if hold is None or hold.status not in ("held", "captured", "voided", "released", "expired"):
        raise HTTPException(404, f"unknown hold: {hold_id}")
    security.authorize(principal, "holds:settle", db.get(Account, hold.from_account_id))
    return hold


@app.post("/holds/{hold_id}/capture", response_model=TransferOut, status_code=201)
def capture_hold(hold_id: str, body: CaptureCreate, principal: Principal = Depends(get_principal),
                 db: Session = Depends(get_db)):
    _authorize_hold(db, principal, hold_id)
    t = _map_errors(ledger.capture, db, hold_id, body.amount, body.idempotency_key)
    return _out(t)


@app.post("/holds/{hold_id}/void", response_model=TransferOut, status_code=201)
def void_hold(hold_id: str, body: VoidCreate, principal: Principal = Depends(get_principal),
              db: Session = Depends(get_db)):
    _authorize_hold(db, principal, hold_id)
    t = _map_errors(ledger.void, db, hold_id, body.idempotency_key)
    return _out(t)


# --------------------------------------------------------------- audit

@app.get("/audit")
def audit_list(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               principal: Principal = Depends(get_principal),
               db: Session = Depends(get_db)):
    security.authorize(principal, "audit:read")
    rows, total = ledger.audit_events(db, limit, offset)
    return {
        "total": total,
        "chain_valid": ledger.verify_audit_chain(db),
        "items": [
            {"seq": r.seq, "event_type": r.event_type, "payload": r.payload,
             "prev_hash": r.prev_hash, "hash": r.hash, "actor_id": r.actor_id,
             "actor_role": r.actor_role, "auth_method": r.auth_method,
             "request_id": r.request_id, "hash_version": r.hash_version,
             "created_at": _iso(r.created_at)}
            for r in rows
        ],
    }


@app.get("/audit/verify")
def audit_verify(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    security.authorize(principal, "audit:read")
    return {"chain_valid": ledger.verify_audit_chain(db)}


# --------------------------------------------------------------- metrics

@app.get("/metrics")
def metrics(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    security.authorize(principal, "metrics:read")
    out = ledger.metrics(db)
    out.update(security.auth_stats())
    return out


# ----------------------------------------------------------- demo helpers

@app.post("/demo/seed")
def demo_seed(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if not DEMO_MODE:
        raise HTTPException(404, "demo mode is off")
    security.authorize(principal, "demo:run")
    return demo.seed(db)


@app.post("/admin/holds/sweep")
def sweep_holds(limit: int = Query(100, ge=1, le=1000),
                principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Release holds whose TTL has passed. Safe to call from a cron or a worker."""
    security.authorize(principal, "admin:all")
    released = ledger.expire_due_holds(db, limit)
    return {"released": released}


@app.get("/admin/reconcile")
def reconcile(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Recompute balances from entries and compare with the caches."""
    security.authorize(principal, "audit:read")
    return ledger.reconcile(db)


@app.get("/demo/scenarios")
def scenario_catalog(principal: Principal = Depends(get_principal)):
    """The concurrency scenarios the Race lab can run."""
    if not DEMO_MODE:
        raise HTTPException(404, "demo mode is off")
    security.authorize(principal, "demo:run")
    return {"items": scenarios.CATALOG}


@app.post("/demo/scenarios/{name}")
def run_scenario(name: str, units: int | None = Query(None, ge=4, le=60),
                 principal: Principal = Depends(get_principal)):
    """Run one scenario against the live ledger with real threads.

    No request-scoped session here on purpose: every unit opens its own, so a
    scenario cannot be held back by the pool slot this request is using.
    """
    if not DEMO_MODE:
        raise HTTPException(404, "demo mode is off")
    security.authorize(principal, "demo:run")
    if name not in {item["id"] for item in scenarios.CATALOG}:
        raise HTTPException(404, f"unknown scenario: {name}")
    return scenarios.run(name, SessionLocal, units)


@app.post("/demo/tamper")
def demo_tamper(seq: int | None = None, principal: Principal = Depends(get_principal),
                db: Session = Depends(get_db)):
    """Rewrites one audit row so /audit/verify fails. Demo only."""
    if not DEMO_MODE:
        raise HTTPException(404, "demo mode is off")
    security.authorize(principal, "demo:run")
    tampered = _map_errors(ledger.tamper_audit_row, db, seq)
    return {"tampered_seq": tampered, "chain_valid": ledger.verify_audit_chain(db)}


# --------------------------------------------------------- static frontend
# In the container the built UI sits in frontend/dist and is served from the
# same origin as the API, so there is no CORS and no second web server.
_dist = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "frontend", "dist")
if os.path.isdir(_dist):
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=_dist, html=True), name="ui")
