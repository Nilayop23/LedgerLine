"""Who is acting, carried on the database session.

The ledger writes audit rows and scopes idempotency keys to the caller, but it
should not have to thread the principal through every function signature. The
session is already passed everywhere, and FastAPI hands the same Session to
the auth dependency and to the endpoint, so the actor rides on `db.info`.

Not a ContextVar on purpose: FastAPI runs sync dependencies and the sync
endpoint in separate context copies, so a ContextVar set in a dependency is
invisible to the endpoint (measured, not guessed - a dependency that sets a
ContextVar and an endpoint that reads it see different values).

Outside a request (CLI, scripts, the concurrency scenarios, tests) no actor is
set and everything records as the system actor, which is what every row
written before auth existed already says.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Actor:
    user_id: str | None = None
    role: str = "system"
    auth_method: str = "system"  # password | jwt | api_key | system
    request_id: str | None = None
    ip: str | None = None


SYSTEM = Actor()
_ACTOR_KEY = "ledgerline_actor"


def set_actor(db, actor: Actor) -> None:
    db.info[_ACTOR_KEY] = actor


def get_actor(db=None) -> Actor:
    if db is None:
        return SYSTEM
    return db.info.get(_ACTOR_KEY) or SYSTEM


def principal_id(db=None) -> str:
    """Stable id used to scope idempotency keys. Anonymous writes are 'system'."""
    return get_actor(db).user_id or "system"
