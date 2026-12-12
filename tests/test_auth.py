"""Authentication and authorization.

The role x endpoint matrix, IDOR attempts, token rotation and reuse, API key
scopes, per-principal idempotency, and the production-config refusal. Every
case asserts the status a caller actually sees, because "403 vs 404" is the
part that leaks whether someone else's account exists.
"""
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp}/auth-tests.db")
os.environ["DEMO_MODE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, security  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from tests.helpers import PASSWORD, auth_headers, make_user  # noqa: E402


def user_headers(email: str, role: str = "customer"):
    """Create a user and return (user, {"Authorization": ...})."""
    user, token = make_user(email, role)
    return user, auth_headers(token)


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    security.login_limiter.reset()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def admin(client):
    user, token = make_user("admin@x.test", "admin")
    return user, auth_headers(token)


def _account(client, headers, name, is_system=False):
    r = client.post("/accounts", json={"name": name, "is_system": is_system}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def _mint(client, admin_headers):
    """The system Mint account, created once and reused (one per currency)."""
    existing = client.get("/accounts?limit=200", headers=admin_headers).json()["items"]
    for item in existing:
        if item["is_system"] and item["name"] == "Mint":
            return item
    return _account(client, admin_headers, "Mint", is_system=True)


def _fund(client, admin_headers, account_id, amount=100_000):
    mint = _mint(client, admin_headers)
    r = client.post("/transfers", json={
        "from_account_id": mint["id"], "to_account_id": account_id,
        "amount": amount, "idempotency_key": f"fund-{account_id}"}, headers=admin_headers)
    assert r.status_code == 201, r.text


def test_requests_without_a_principal_are_rejected(client):
    for method, path in [("get", "/accounts"), ("get", "/transfers"),
                         ("get", "/audit"), ("get", "/metrics"), ("post", "/accounts")]:
        r = getattr(client, method)(path, **({"json": {"name": "x"}} if method == "post" else {}))
        assert r.status_code == 401, (method, path, r.text)
        assert r.headers["WWW-Authenticate"].startswith("Bearer")


def test_login_returns_tokens_and_me_reports_the_role(client):
    user, _ = user_headers("cust@x.test", "customer")
    r = client.post("/auth/login", json={"email": "cust@x.test", "password": PASSWORD})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] > 0
    assert body["user"]["role"] == "customer"

    me = client.get("/auth/me", headers=auth_headers(body["access_token"]))
    assert me.status_code == 200
    assert me.json()["email"] == "cust@x.test" and me.json()["id"] == user.id


def test_passwords_are_argon2id_and_refresh_tokens_are_hashed(client):
    from sqlalchemy import select

    from app.models import RefreshToken

    user, _ = user_headers("hash@x.test", "customer")
    assert user.password_hash.startswith("$argon2id$")
    assert PASSWORD not in user.password_hash

    tokens = client.post("/auth/login", json={"email": "hash@x.test", "password": PASSWORD}).json()
    db = SessionLocal()
    try:
        rows = db.execute(select(RefreshToken)).scalars().all()
        assert rows and all(r.token_hash != tokens["refresh_token"] for r in rows)
        assert all(len(r.token_hash) == 64 for r in rows)
    finally:
        db.close()


def test_wrong_password_then_lockout(client):
    user_headers("lock@x.test", "customer")
    for _ in range(4):
        assert client.post("/auth/login", json={"email": "lock@x.test",
                                                "password": "wrong-password"}).status_code == 401
    fifth = client.post("/auth/login", json={"email": "lock@x.test", "password": "wrong-password"})
    assert fifth.status_code == 423 and fifth.json()["detail"] == "account_locked"
    # correct password does not help while locked
    assert client.post("/auth/login", json={"email": "lock@x.test",
                                            "password": PASSWORD}).status_code == 423


def test_unknown_email_looks_the_same_as_a_wrong_password(client):
    r = client.post("/auth/login", json={"email": "nobody@x.test", "password": "whatever-1"})
    assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials"


def test_login_is_rate_limited(client):
    user_headers("rate@x.test", "customer")
    codes = [client.post("/auth/login", json={"email": "rate@x.test", "password": "nope-nope-nope"})
             .status_code for _ in range(11)]
    assert codes[-1] == 429


def test_expired_access_token_is_rejected(client, monkeypatch):
    user, _ = user_headers("exp@x.test", "customer")
    monkeypatch.setenv("ACCESS_TOKEN_TTL_SECONDS", "-5")
    token, _ttl = auth.issue_access_token(user)
    r = client.get("/accounts", headers=auth_headers(token))
    assert r.status_code == 401 and r.json()["detail"] == "token_expired"


def test_refresh_rotates_and_reuse_revokes_the_family(client):
    user_headers("rot@x.test", "customer")
    first = client.post("/auth/login", json={"email": "rot@x.test", "password": PASSWORD}).json()
    second = client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert second.status_code == 200, second.text
    assert second.json()["refresh_token"] != first["refresh_token"]

    # replaying the rotated token is what a stolen token looks like
    replay = client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 401 and replay.json()["detail"] == "refresh_reuse"

    # and the whole family is now dead, including the newest token
    after = client.post("/auth/refresh", json={"refresh_token": second.json()["refresh_token"]})
    assert after.status_code == 401


def test_logout_revokes_the_session(client):
    user_headers("out@x.test", "customer")
    tokens = client.post("/auth/login", json={"email": "out@x.test", "password": PASSWORD}).json()
    assert client.post("/auth/logout", json={"refresh_token": tokens["refresh_token"]}).json()["revoked"]
    again = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert again.status_code == 401


def test_customer_only_sees_and_moves_their_own_money(client, admin):
    _admin_user, admin_headers = admin
    alice, alice_headers = user_headers("alice@x.test", "customer")
    bob, bob_headers = user_headers("bob@x.test", "customer")
    alice_acct = _account(client, alice_headers, "Alice")
    bob_acct = _account(client, bob_headers, "Bob")
    _fund(client, admin_headers, alice_acct["id"])

    listed = client.get("/accounts", headers=alice_headers).json()
    assert [i["id"] for i in listed["items"]] == [alice_acct["id"]]

    # someone else's account answers exactly like a missing one
    assert client.get(f"/accounts/{bob_acct['id']}", headers=alice_headers).status_code == 404
    assert client.get(f"/accounts/{bob_acct['id']}/history", headers=alice_headers).status_code == 404
    assert client.get("/accounts/does-not-exist", headers=alice_headers).status_code == 404

    # cannot take money out of an account they do not own
    r = client.post("/transfers", json={"from_account_id": bob_acct["id"],
                                        "to_account_id": alice_acct["id"], "amount": 100,
                                        "idempotency_key": "steal"}, headers=alice_headers)
    assert r.status_code == 404
    # but paying someone else is allowed, and leaves their account unreadable
    r = client.post("/transfers", json={"from_account_id": alice_acct["id"],
                                        "to_account_id": bob_acct["id"], "amount": 100,
                                        "idempotency_key": "gift"}, headers=alice_headers)
    assert r.status_code == 201, r.text
    assert client.get(f"/accounts/{bob_acct['id']}", headers=alice_headers).status_code == 404
    bob_transfers = client.get("/transfers", headers=bob_headers).json()
    assert any(t["id"] == r.json()["id"] for t in bob_transfers["items"])

    # and cannot mint a system account for themselves
    r = client.post("/accounts", json={"name": "Mint2", "is_system": True}, headers=alice_headers)
    assert r.status_code == 403


def test_customer_cannot_read_the_audit_log_or_metrics(client, admin):
    _u, admin_headers = admin
    _alice, alice_headers = user_headers("nosey@x.test", "customer")
    assert client.get("/audit", headers=alice_headers).status_code == 403
    assert client.get("/audit/verify", headers=alice_headers).status_code == 403
    assert client.get("/metrics", headers=alice_headers).status_code == 403
    assert client.get("/audit", headers=admin_headers).status_code == 200


def test_auditor_reads_everything_and_writes_nothing(client, admin):
    _u, admin_headers = admin
    _aud, auditor_headers = user_headers("aud@x.test", "auditor")
    _cust, cust_headers = user_headers("paying@x.test", "customer")
    acct = _account(client, cust_headers, "Paying")

    assert client.get("/accounts", headers=auditor_headers).status_code == 200
    assert client.get(f"/accounts/{acct['id']}", headers=auditor_headers).status_code == 200
    assert client.get("/audit", headers=auditor_headers).status_code == 200
    assert client.get("/metrics", headers=auditor_headers).status_code == 200

    assert client.post("/accounts", json={"name": "nope"}, headers=auditor_headers).status_code == 403
    assert client.post("/transfers", json={
        "from_account_id": acct["id"], "to_account_id": acct["id"], "amount": 10,
        "idempotency_key": "auditor-write"}, headers=auditor_headers).status_code == 403


def test_api_key_scopes_narrow_the_owner(client, admin):
    _u, admin_headers = admin
    created = client.post("/auth/api-keys", json={"name": "read-only", "scopes": ["read"]},
                          headers=admin_headers)
    assert created.status_code == 201, created.text
    key = created.json()["api_key"]
    assert key.startswith("lk_")

    # the plaintext key is never stored or returned again
    listed = client.get("/auth/api-keys", headers=admin_headers).json()["items"]
    assert all(item["prefix"] != key and "api_key" not in item for item in listed)

    assert client.get("/accounts", headers={"X-API-Key": key}).status_code == 200
    assert client.post("/accounts", json={"name": "nope"},
                       headers={"X-API-Key": key}).status_code == 403
    # a key cannot mint another key
    assert client.post("/auth/api-keys", json={"name": "child"},
                       headers={"X-API-Key": key}).status_code == 403

    # revoke, then the key stops working
    key_id = created.json()["id"]
    assert client.delete(f"/auth/api-keys/{key_id}", headers=admin_headers).status_code == 200
    assert client.get("/accounts", headers={"X-API-Key": key}).status_code == 401
    assert client.get("/accounts", headers={"X-API-Key": "lk_deadbeef_nope"}).status_code == 401


def test_api_key_scopes_are_capped_by_the_role(client):
    _cust, cust_headers = user_headers("scoped@x.test", "customer")
    r = client.post("/auth/api-keys", json={"name": "sneaky", "scopes": ["admin"]},
                    headers=cust_headers)
    assert r.status_code == 422


def test_idempotency_keys_are_scoped_per_principal(client, admin):
    _u, admin_headers = admin
    _a, a_headers = user_headers("ida@x.test", "customer")
    _b, b_headers = user_headers("idb@x.test", "customer")
    a1 = _account(client, a_headers, "A1")
    a2 = _account(client, a_headers, "A2")
    b1 = _account(client, b_headers, "B1")
    b2 = _account(client, b_headers, "B2")
    _fund(client, admin_headers, a1["id"])
    _fund(client, admin_headers, b1["id"])

    payload = {"amount": 500, "idempotency_key": "same-key"}
    ra = client.post("/transfers", json={**payload, "from_account_id": a1["id"],
                                         "to_account_id": a2["id"]}, headers=a_headers)
    rb = client.post("/transfers", json={**payload, "from_account_id": b1["id"],
                                         "to_account_id": b2["id"]}, headers=b_headers)
    assert ra.status_code == 201 and rb.status_code == 201
    assert ra.json()["id"] != rb.json()["id"]

    # replay within one principal still returns the same transfer
    again = client.post("/transfers", json={**payload, "from_account_id": a1["id"],
                                            "to_account_id": a2["id"]}, headers=a_headers)
    assert again.status_code == 201 and again.json()["id"] == ra.json()["id"]


def test_audit_rows_record_the_actor_and_stay_verifiable(client, admin):
    user, admin_headers = admin
    mint = _account(client, admin_headers, "Mint", is_system=True)
    acct = _account(client, admin_headers, "Treasury")
    client.post("/transfers", json={"from_account_id": mint["id"], "to_account_id": acct["id"],
                                    "amount": 1000, "idempotency_key": "audited"},
                headers=admin_headers)
    audit = client.get("/audit?limit=5", headers=admin_headers).json()
    assert audit["chain_valid"] is True
    row = audit["items"][0]
    assert row["actor_id"] == user.id and row["actor_role"] == "admin"
    assert row["auth_method"] == "jwt" and row["hash_version"] == 2
    assert row["request_id"]


def test_request_id_and_security_headers(client):
    r = client.get("/health", headers={"X-Request-ID": "abc123"})
    assert r.headers["X-Request-ID"] == "abc123"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert client.get("/health").headers["X-Request-ID"]  # generated when absent


def test_production_refuses_development_defaults(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(auth.ConfigError):
        auth.enforce_production_settings()

    monkeypatch.setenv("JWT_SECRET", auth.DEV_JWT_SECRET)
    with pytest.raises(auth.ConfigError):
        auth.enforce_production_settings()

    monkeypatch.setenv("JWT_SECRET", "k" * 40)
    monkeypatch.setenv("DEMO_MODE", "1")
    with pytest.raises(auth.ConfigError):
        auth.enforce_production_settings()

    monkeypatch.setenv("DEMO_MODE", "0")
    auth.enforce_production_settings()  # a real secret and demo off: allowed


def test_customer_cannot_settle_someone_elses_hold(client, admin):
    _u, admin_headers = admin
    _alice, alice_headers = user_headers("holda@x.test", "customer")
    _bob, bob_headers = user_headers("holdb@x.test", "customer")
    alice_acct = _account(client, alice_headers, "Alice")
    bob_acct = _account(client, bob_headers, "Bob")
    _fund(client, admin_headers, alice_acct["id"])
    hold = client.post("/holds", json={"from_account_id": alice_acct["id"],
                                       "to_account_id": bob_acct["id"], "amount": 1000,
                                       "idempotency_key": "h1"}, headers=alice_headers)
    assert hold.status_code == 201, hold.text
    hold_id = hold.json()["id"]
    assert client.post(f"/holds/{hold_id}/void", json={"idempotency_key": "v1"},
                       headers=bob_headers).status_code == 404
    assert client.post(f"/holds/{hold_id}/void", json={"idempotency_key": "v1"},
                       headers=alice_headers).status_code == 201
