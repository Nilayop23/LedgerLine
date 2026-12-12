"""Authorization: who may do what to which account.

Deny by default. The rule table is small on purpose, so it can be read in one
screen:

  admin     everything
  customer  read and write, but only on accounts they own; anyone else's
            account answers 404, not 403, so ids cannot be probed
  auditor   read only, across the whole ledger, never a write

An API key carries a subset of its owner's scopes, so a read-only key held by
an admin still cannot move money.
"""
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from . import auth
from .context import Actor, set_actor
from .db import get_db
from .models import Account
from .roles import ADMIN, AUDITOR, CUSTOMER

# Ordinary reads a customer may do on their own data.
READ_ACTIONS = {"accounts:read", "transfers:read"}
# Ledger-wide reads: the audit chain and the counters are operator surfaces,
# so customers are kept out of them entirely.
AUDIT_ACTIONS = {"audit:read", "metrics:read"}
WRITE_ACTIONS = {"accounts:create", "transfers:create", "holds:create", "holds:settle"}
ADMIN_ACTIONS = {"admin:all", "demo:run", "users:manage"}

SCOPE_FOR_ACTION = {
    **{a: "read" for a in READ_ACTIONS},
    **{a: "read" for a in AUDIT_ACTIONS},
    **{a: "write" for a in WRITE_ACTIONS},
}


# Process-local counters; a multi-worker deployment adds them up per worker.
_AUTH_STATS = {"auth_failures": 0, "unauthorized": 0, "forbidden": 0}


def note_auth_failure() -> None:
    _AUTH_STATS["auth_failures"] += 1


def note_status(status: int) -> None:
    if status == 401:
        _AUTH_STATS["unauthorized"] += 1
    elif status == 403:
        _AUTH_STATS["forbidden"] += 1


def auth_stats() -> dict:
    return dict(_AUTH_STATS)


def reset_auth_stats() -> None:
    for key in _AUTH_STATS:
        _AUTH_STATS[key] = 0


@dataclass(frozen=True)
class Principal:
    user_id: str | None
    email: str
    role: str
    auth_method: str
    scopes: frozenset[str] = field(default_factory=frozenset)
    key_id: str | None = None

    @property
    def is_api_key(self) -> bool:
        return self.key_id is not None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def get_principal(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    db: Session = Depends(get_db),  # noqa: B008 - FastAPI's dependency idiom
) -> Principal:
    """Resolve the caller from a bearer JWT or an API key header."""
    if x_api_key:
        try:
            user, key, scopes = auth.resolve_api_key(db, x_api_key.strip())
        except auth.AuthError as exc:
            raise _unauthorized(exc.code) from exc
        principal = Principal(user.id, user.email, user.role, "api_key", scopes, key.id)
    elif authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        try:
            claims = auth.decode_access_token(token)
        except auth.AuthError as exc:
            raise _unauthorized(exc.code) from exc
        from .models import User  # local import: avoids a cycle at module load
        user = db.get(User, claims.get("sub"))
        if user is None or not user.is_active:
            raise _unauthorized("account_disabled")
        principal = Principal(user.id, user.email, user.role, "jwt")
    else:
        raise _unauthorized("authentication required")

    request.state.user_id = principal.user_id
    request.state.role = principal.role
    set_actor(db, Actor(user_id=principal.user_id, role=principal.role,
                        auth_method=principal.auth_method,
                        request_id=getattr(request.state, "request_id", None),
                        ip=request.client.host if request.client else None))
    return principal


def authorize(principal: Principal, action: str, account: Account | None = None) -> None:
    """Raise 403/404 unless this principal may perform `action` on `account`."""
    if action in ADMIN_ACTIONS:
        if principal.role != ADMIN:
            raise HTTPException(403, f"forbidden: {action} needs an admin")
    elif principal.role == ADMIN:
        pass
    elif principal.role == AUDITOR:
        if action not in READ_ACTIONS and action not in AUDIT_ACTIONS:
            raise HTTPException(403, f"forbidden: auditors cannot {action}")
    elif principal.role == CUSTOMER:
        if action not in READ_ACTIONS and action not in WRITE_ACTIONS:
            raise HTTPException(403, f"forbidden: {action}")
    else:
        raise HTTPException(403, f"forbidden: unknown role {principal.role}")

    if principal.is_api_key:
        needed = SCOPE_FOR_ACTION.get(action)
        if needed and needed not in principal.scopes:
            raise HTTPException(403, f"forbidden: api key lacks the '{needed}' scope")

    if account is not None and principal.role == CUSTOMER:
        if account.owner_id != principal.user_id:
            # Same answer as a missing account: ids must not be enumerable.
            raise HTTPException(404, f"unknown account: {account.id}")


class LoginRateLimiter:
    """Sliding window per client address, for the login endpoint.

    Per process: with several workers each gets its own window. That is honest
    for this size of deployment (the database-backed lockout above is the real
    defence); a shared counter store is the answer if we scale out.
    """

    def __init__(self, limit: int = 10, window_seconds: int = 60):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque] = {}

    def check(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._hits.setdefault(key, deque())
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= self.limit:
            raise HTTPException(429, "too many login attempts, slow down")
        bucket.append(now)

    def reset(self) -> None:
        self._hits.clear()


login_limiter = LoginRateLimiter()
