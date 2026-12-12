"""Phase 4: pagination, filters, statement reconciliation, error shape, probes."""
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp}/ops-tests.db")
os.environ["DEMO_MODE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import security  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.main import app  # noqa: E402
from tests.helpers import auth_headers, make_user  # noqa: E402


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    security.login_limiter.reset()
    security.reset_auth_stats()
    _admin, token = make_user("admin@ops.test", "admin")
    with TestClient(app) as c:
        c.headers.update(auth_headers(token))
        yield c


@pytest.fixture()
def funded(client):
    mint = client.post("/accounts", json={"name": "Mint", "is_system": True}).json()
    alice = client.post("/accounts", json={"name": "Alice"}).json()
    bob = client.post("/accounts", json={"name": "Bob"}).json()
    client.post("/transfers", json={"from_account_id": mint["id"], "to_account_id": alice["id"],
                                    "amount": 10_000, "idempotency_key": "seed"})
    for i in range(5):
        client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                        "amount": 100, "idempotency_key": f"t-{i}"})
    return alice, bob


def test_cursor_pagination_walks_every_row_once(client, funded):
    alice, _bob = funded
    seen = []
    cursor = None
    body = {"total": 0}
    for _ in range(10):
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        body = client.get(f"/accounts/{alice['id']}/history", params=params).json()
        seen.extend(item["entry_id"] for item in body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 6 and len(set(seen)) == 6  # seed + 5, no duplicates
    assert body["total"] == 6


def test_history_filters(client, funded):
    alice, _bob = funded
    out = client.get(f"/accounts/{alice['id']}/history?direction=out&limit=50").json()
    assert out["total"] == 5 and all(i["amount"] < 0 for i in out["items"])
    incoming = client.get(f"/accounts/{alice['id']}/history?direction=in&limit=50").json()
    assert incoming["total"] == 1 and incoming["items"][0]["amount"] == 10_000

    empty = client.get(f"/accounts/{alice['id']}/history?date_from=2099-01-01").json()
    assert empty["total"] == 0 and empty["items"] == []

    posted = client.get(f"/accounts/{alice['id']}/history?status=posted&limit=50").json()
    assert posted["total"] == 6
    assert client.get(f"/accounts/{alice['id']}/history?direction=sideways").status_code == 422


def test_statement_reconciles_to_its_own_entries(client, funded):
    alice, _bob = funded
    body = client.get(f"/accounts/{alice['id']}/statement").json()
    assert body["reconciles"] is True
    assert body["closing_balance"] == body["opening_balance"] + body["movement"]
    assert body["movement"] == sum(item["amount"] for item in body["items"])
    assert body["closing_balance"] == 10_000 - 500


def test_one_error_shape_with_a_stable_code_and_request_id(client):
    r = client.post("/transfers", json={"from_account_id": "nope", "to_account_id": "nope2",
                                        "amount": 100, "idempotency_key": "x"})
    assert r.status_code == 404
    body = r.json()
    assert set(body) == {"detail", "code", "request_id"}
    assert body["code"] == "not_found"
    assert body["request_id"] == r.headers["X-Request-ID"]

    bad = client.post("/transfers", json={"from_account_id": "a", "to_account_id": "b",
                                          "amount": -5, "idempotency_key": "x"})
    assert bad.status_code == 422
    assert bad.json()["code"] == "unprocessable"


def test_probes(client):
    assert client.get("/healthz").json() == {"status": "alive"}
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["database"] == "ok"


def test_metrics_carry_the_auth_counters(client):
    client.post("/auth/login", json={"email": "ghost@ops.test", "password": "nope-nope-nope"})
    client.get("/accounts", headers={"Authorization": "Bearer garbage"})
    metrics = client.get("/metrics").json()
    assert metrics["auth_failures"] >= 1
    assert metrics["unauthorized"] >= 1
    assert "lock_retries" in metrics and "deadlock_retries" in metrics
    assert "idempotent_replays" in metrics
