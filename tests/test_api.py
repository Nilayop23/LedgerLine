"""API-level tests: the HTTP contract, not just the service layer.

These cover every status mapping the frontend depends on, plus the read
endpoints (list, history, statement, audit, metrics) and the demo helpers.
"""
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/api-tests.db"
os.environ["DEMO_MODE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, engine  # noqa: E402
from app.main import app  # noqa: E402
from tests.helpers import auth_headers, make_user  # noqa: E402


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with TestClient(app) as c:
        # Every existing test now runs as an admin: the only change auth made to
        # this file. Authorization itself is tested in tests/test_auth.py.
        _admin, token = make_user("admin@test.local", "admin")
        c.headers.update(auth_headers(token))
        yield c


def account(client, name, currency="INR", is_system=False):
    r = client.post("/accounts", json={"name": name, "currency": currency, "is_system": is_system})
    assert r.status_code == 201, r.text
    return r.json()


def funded(client, amount=10_000):
    mint = account(client, "Mint", is_system=True)
    alice = account(client, "Alice")
    bob = account(client, "Bob")
    r = client.post("/transfers", json={"from_account_id": mint["id"], "to_account_id": alice["id"],
                                        "amount": amount, "idempotency_key": "seed-1"})
    assert r.status_code == 201, r.text
    return alice, bob


def balance(client, acct_id):
    return client.get(f"/accounts/{acct_id}").json()["balance"]


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_create_and_list_accounts(client):
    account(client, "Alice")
    r = client.get("/accounts")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["name"] == "Alice"
    assert body["items"][0]["balance"] == 0


def test_unknown_account_is_404(client):
    assert client.get("/accounts/nope").status_code == 404
    assert client.get("/accounts/nope/history").status_code == 404
    assert client.get("/accounts/nope/statement").status_code == 404


def test_transfer_moves_money(client):
    alice, bob = funded(client)
    r = client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                        "amount": 2_500, "idempotency_key": "t-1",
                                        "description": "test"})
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "posted"
    assert balance(client, alice["id"]) == 7_500
    assert balance(client, bob["id"]) == 2_500


def test_insufficient_funds_is_422(client):
    alice, bob = funded(client, amount=100)
    r = client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                        "amount": 101, "idempotency_key": "t-1"})
    assert r.status_code == 422


def test_same_account_is_400(client):
    alice, _ = funded(client)
    r = client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": alice["id"],
                                        "amount": 100, "idempotency_key": "t-1"})
    assert r.status_code == 400


def test_negative_amount_is_rejected_by_schema(client):
    alice, bob = funded(client)
    r = client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                        "amount": -5, "idempotency_key": "t-1"})
    assert r.status_code == 422


def test_key_reuse_with_new_amount_is_409(client):
    alice, bob = funded(client)
    payload = {"from_account_id": alice["id"], "to_account_id": bob["id"],
               "amount": 500, "idempotency_key": "same"}
    assert client.post("/transfers", json=payload).status_code == 201
    payload["amount"] = 900
    assert client.post("/transfers", json=payload).status_code == 409


def test_retry_returns_the_same_transfer(client):
    alice, bob = funded(client)
    payload = {"from_account_id": alice["id"], "to_account_id": bob["id"],
               "amount": 500, "idempotency_key": "same"}
    first = client.post("/transfers", json=payload).json()
    second = client.post("/transfers", json=payload).json()
    assert first["id"] == second["id"]
    assert balance(client, alice["id"]) == 9_500


def test_currency_mismatch_is_400(client):
    mint = account(client, "Mint", is_system=True)
    inr = account(client, "Alice", currency="INR")
    usd = account(client, "Bob", currency="USD")
    client.post("/transfers", json={"from_account_id": mint["id"], "to_account_id": inr["id"],
                                    "amount": 1_000, "idempotency_key": "seed-1"})
    r = client.post("/transfers", json={"from_account_id": inr["id"], "to_account_id": usd["id"],
                                        "amount": 100, "idempotency_key": "t-1"})
    assert r.status_code == 400


def test_hold_capture_void_lifecycle_over_http(client):
    alice, bob = funded(client)
    h = client.post("/holds", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                    "amount": 3_000, "idempotency_key": "h-1"})
    assert h.status_code == 201, h.text
    hold_id = h.json()["id"]
    assert balance(client, alice["id"]) == 7_000

    cap = client.post(f"/holds/{hold_id}/capture", json={"amount": 2_000, "idempotency_key": "c-1"})
    assert cap.status_code == 201 and cap.json()["status"] == "captured"
    assert balance(client, bob["id"]) == 2_000
    assert balance(client, alice["id"]) == 8_000  # 1_000 auto-released

    again = client.post(f"/holds/{hold_id}/capture", json={"amount": 2_000, "idempotency_key": "c-1"})
    assert again.json()["id"] == cap.json()["id"]        # idempotent
    # Phase 1: a hold settles once, and losing that race is a conflict (409),
    # not a generic 400. The hold is in a final state, so the state machine says
    # "conflict", and that is what a client should retry-free on.
    extra = client.post(f"/holds/{hold_id}/capture", json={"amount": 1_000, "idempotency_key": "c-2"})
    assert extra.status_code == 409
    assert extra.json()["detail"].startswith("hold_conflict")
    voided = client.post(f"/holds/{hold_id}/void", json={"idempotency_key": "v-1"})
    assert voided.status_code == 409


def test_void_releases_and_unknown_hold_is_404(client):
    alice, bob = funded(client)
    hold_id = client.post("/holds", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                          "amount": 3_000, "idempotency_key": "h-1"}).json()["id"]
    r = client.post(f"/holds/{hold_id}/void", json={"idempotency_key": "v-1"})
    assert r.status_code == 201 and r.json()["status"] == "released"
    assert balance(client, alice["id"]) == 10_000
    assert client.post("/holds/missing/void", json={"idempotency_key": "v-2"}).status_code == 404


def test_history_has_running_balance_and_paginates(client):
    alice, bob = funded(client)
    for i in range(5):
        client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                        "amount": 100, "idempotency_key": f"t-{i}"})
    r = client.get(f"/accounts/{alice['id']}/history?limit=3&offset=0")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 6                       # seed + 5
    assert len(body["items"]) == 3
    assert body["items"][0]["direction"] == "out"
    assert body["items"][0]["running_balance"] == 9_500   # newest first
    assert body["items"][-1]["running_balance"] == 9_700


def test_statement_json_and_csv(client):
    alice, bob = funded(client)
    client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                    "amount": 1_000, "idempotency_key": "t-1"})
    js = client.get(f"/accounts/{alice['id']}/statement").json()
    assert js["closing_balance"] == 9_000
    assert [row["running_balance"] for row in js["items"]] == [10_000, 9_000]

    csv_resp = client.get(f"/accounts/{alice['id']}/statement?format=csv")
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    lines = csv_resp.text.strip().splitlines()
    assert lines[0].startswith("entry_id,created_at")
    assert len(lines) == 3


def test_metrics_reports_a_balanced_ledger(client):
    funded(client)
    m = client.get("/metrics").json()
    assert m["accounts"] == 3
    assert m["transfers"] == 1
    assert m["transfers_by_status"]["posted"] == 1
    assert m["system_balance_minor"] == 0        # double-entry invariant
    assert m["audit_chain_valid"] is True


def test_audit_list_and_tamper_detection(client):
    funded(client)
    listing = client.get("/audit").json()
    assert listing["total"] >= 1
    assert listing["chain_valid"] is True
    assert {"seq", "event_type", "payload", "prev_hash", "hash"} <= set(listing["items"][0])

    tampered = client.post("/demo/tamper").json()
    assert tampered["chain_valid"] is False
    assert client.get("/audit/verify").json()["chain_valid"] is False


def test_demo_seed_is_idempotent(client):
    first = client.post("/demo/seed").json()
    second = client.post("/demo/seed").json()
    assert first["accounts"] == 4
    # the seed now also creates the three demo logins (admin, customer, auditor)
    assert first["users"] == 3
    assert second == {"users": 0, "accounts": 0, "transfers": 0, "holds": 0, "captures": 0}

    accounts = client.get("/accounts").json()
    # 4 seeded accounts plus the per-currency HOLD clearing account the hold
    # flow creates on demand.
    assert accounts["total"] == 5
    assert any(a["name"] == "HOLD:INR" for a in accounts["items"])
    metrics = client.get("/metrics").json()
    assert metrics["system_balance_minor"] == 0
    assert metrics["audit_chain_valid"] is True


def test_transfer_detail_shows_both_legs(client):
    alice, bob = funded(client)
    t = client.post("/transfers", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                        "amount": 1_500, "idempotency_key": "t-1"}).json()
    detail = client.get(f"/transfers/{t['id']}")
    assert detail.status_code == 200
    legs = detail.json()["entries"]
    assert len(legs) == 2
    assert sum(leg["amount"] for leg in legs) == 0          # the double entry
    assert {leg["amount"] for leg in legs} == {-1_500, 1_500}
    assert client.get("/transfers/missing").status_code == 404


def test_scenario_catalog_and_run(client):
    catalog = client.get("/demo/scenarios").json()["items"]
    ids = [item["id"] for item in catalog]
    assert {"overspend", "deadlock", "hold-race", "same-key", "mixed"} <= set(ids)

    run = client.post("/demo/scenarios/hold-race?units=8")
    assert run.status_code == 200
    body = run.json()
    assert body["scenario"] == "hold-race"
    assert body["units_total"] == 8
    assert body["passed"] is True
    assert body["counts"]["ok"] == 1
    assert all(v["ok"] for v in body["verdicts"])

    assert client.post("/demo/scenarios/nope").status_code == 404


def test_expired_hold_is_a_conflict_and_the_sweeper_releases_it(client):
    alice, bob = funded(client)
    h = client.post("/holds", json={"from_account_id": alice["id"], "to_account_id": bob["id"],
                                    "amount": 3_000, "idempotency_key": "h-exp",
                                    "ttl_seconds": -1})
    assert h.status_code == 201, h.text
    hold_id = h.json()["id"]
    assert h.json()["expires_at"] is not None

    cap = client.post(f"/holds/{hold_id}/capture", json={"amount": 3_000, "idempotency_key": "c-exp"})
    assert cap.status_code == 409
    assert cap.json()["detail"].startswith("hold_expired")

    sweep = client.post("/admin/holds/sweep")
    assert sweep.status_code == 200
    assert sweep.json()["released"] >= 1
    assert client.post("/admin/holds/sweep").json()["released"] == 0

    assert balance(client, alice["id"]) == 10_000
    assert balance(client, bob["id"]) == 0
    metrics = client.get("/metrics").json()
    assert metrics["holds_expired"] >= 1
    assert metrics["audit_chain_valid"] is True
