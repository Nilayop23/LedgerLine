# Ledgerline

A double-entry payment ledger with a control-room UI. Every money movement is
balanced, idempotent, concurrency-safe and recorded in a tamper-evident audit
chain - and the browser shows each of those properties happening instead of
asserting them.

![Command deck](docs/screenshots/deck.jpg)

## What it guarantees

1. **Double-entry.** Every transfer writes a debit and a credit of equal amount.
   The sum of all entries in the system is always zero, and an account's balance
   is *derived* from its entries, never stored.
2. **Idempotency.** Every operation carries a client key. A retry returns the
   original result; the same key with a different payload is refused with `409`.
   A same-key race on PostgreSQL - surfacing at flush or at commit - resolves to
   the operation that won, never a 500.
3. **Concurrency safety.** Accounts are locked in sorted id order before any
   balance is read (`SELECT ... FOR UPDATE` on PostgreSQL, one process-wide
   write lock on SQLite), so two parallel debits cannot both spend the same
   money and opposite-direction transfers cannot deadlock.
4. **Tamper-evident audit.** Each state change appends a row whose hash is
   `sha256(prev_hash | event_type | payload)`. Editing history breaks every hash
   after it, and `/audit/verify` reports it. The chain has exactly one writer at
   a time, so concurrent writers cannot fork it.

## Auth and roles

Three roles, one authorization module (`app/security.py`).

| surface | admin | customer | auditor |
|---|---|---|---|
| read accounts and transfers | yes | own accounts only | yes |
| create transfers, holds, capture, void | yes | from own accounts | no |
| create accounts, manage API keys | yes | no | no |
| audit chain, metrics | yes | no | yes |
| demo and admin routes | yes | no | no |

- Access token: signed JWT, 15 minutes. Refresh token: 30 days, rotated on
  every use, and reuse of a revoked one revokes the whole family.
- Five bad passwords locks the account for fifteen minutes (`423`).
- API keys are shown once, stored hashed, and their scopes are capped by the
  role they were issued under.
- Every response carries `X-Request-ID`, and that id is written into the audit
  row, so a receipt on screen traces to one line of the chain.

![Login](docs/screenshots/login.jpg)

Demo logins (only when `DEMO_MODE=1`): `admin@ledgerline.local`,
`customer@ledgerline.local`, `auditor@ledgerline.local`, password from
`DEMO_PASSWORD`.

## The screens

| Transfer lab | Scenario lab |
|---|---|
| ![Transfer lab](docs/screenshots/transfer-lab.jpg) | ![Scenario lab](docs/screenshots/scenario-lab.jpg) |
| Send the same request twice: one transfer id, one debit. The two legs are printed underneath. | Five concurrency scenarios, each run with real threads and judged by its own verdict list. |

![Race lab: mixed workload](docs/screenshots/race-lab.jpg)

One scenario, one tile per unit, one verdict per promise: 38 units committed, 10
refused by the ledger, and the invariant strip at the bottom still shows the
entries summing to zero with a linear audit chain.

![Audit chain](docs/screenshots/audit-chain.jpg)

The audit screen recomputes the whole chain on demand, and the "tamper" button
rewrites one stored payload with a plain SQL update so the failure is real.

## How it is built

```
 browser (React 18 + Vite, no UI library)
        |  fetch /accounts /transfers /holds /audit /metrics
        v
 FastAPI (app/main.py)  ->  service layer (app/ledger.py)  ->  SQLAlchemy
                                    |                            |
                        locks, idempotency,                PostgreSQL 16
                        audit chain, funds check           (SQLite for tests)
```

In the container the API serves the built UI from the same origin, so there is
no second web server and no CORS in production.

## Data model (8 tables)

| Table | Purpose |
|---|---|
| `accounts` | named accounts; system accounts (Mint, `HOLD:<currency>`) may go negative |
| `transfers` | one row per movement, unique idempotency key, `hold_id` links a capture or release to its hold |
| `entries` | the two signed legs of every transfer (`-` debit, `+` credit) |
| `idempotency_keys` | key -> request hash + resulting transfer id |
| `audit_log` | hash-chained, append-only event log (`hash_version` says what the hash covers) |
| `users` | email, password hash, role, failed logins, lockout window |
| `refresh_tokens` | one row per issued refresh token, rotation family, revocation |
| `api_keys` | hashed key, role, scope ceiling, last used |

Money is integer minor units (paise) everywhere. Floats are never used for money.

## API

| Method | Path | Notes |
|---|---|---|
| `POST` | `/auth/login` | email + password -> access and refresh token |
| `POST` | `/auth/refresh` | rotate the refresh token, new access token |
| `POST` | `/auth/logout` | revoke the presented refresh token |
| `GET` | `/auth/me` | who the caller is |
| `POST` `GET` `DELETE` | `/auth/api-keys` | issue, list and revoke API keys |
| `POST` | `/accounts` | create an account |
| `GET` | `/accounts` | list with derived balances, paginated |
| `GET` | `/accounts/{id}` | one account with balance |
| `GET` | `/accounts/{id}/history` | entries newest first with running balance |
| `GET` | `/accounts/{id}/statement?format=csv` | full statement, JSON or CSV |
| `POST` | `/transfers` | move money (idempotent) |
| `GET` | `/transfers` | list, filter by account or status |
| `GET` | `/transfers/{id}` | one transfer with both of its legs |
| `POST` | `/holds` | reserve funds for a payee |
| `POST` | `/holds/{id}/capture` | charge held funds, partial allowed |
| `POST` | `/holds/{id}/void` | release the reservation |
| `GET` | `/audit` | recent audit rows + chain status |
| `GET` | `/audit/verify` | recompute the chain |
| `GET` | `/metrics` | counts, volumes, invariant, chain status |
| `POST` | `/demo/seed` | idempotent demo data (DEMO_MODE only) |
| `POST` | `/transfers/{id}/reverse` | post the compensating transfer |
| `POST` | `/admin/holds/sweep` | release expired holds |
| `GET` | `/admin/reconcile` | entries vs cached balances, both directions |
| `GET` | `/health` `/healthz` `/readyz` | liveness and readiness |
| `POST` | `/demo/scenarios/{name}` | run a concurrency scenario (DEMO_MODE only) |
| `POST` | `/demo/tamper` | rewrite one audit row (DEMO_MODE only) |

## Hold design

`hold(source, payee, amount)` reserves funds by moving them into the per-currency
`HOLD:<currency>` system account, so the source's balance immediately reflects
the reservation. `capture(hold, amount <= held)` pays the payee once and
auto-releases the remainder to the source in the same transaction. `void(hold)`
releases everything. A hold allows exactly one capture; partial capture is
allowed; holds expire (see below) so an abandoned authorisation cannot hold
funds forever.

## Concurrency scenarios

The Race lab is not a single canned demo. Five scenarios run server-side with
real threads, one per unit, all released together on a barrier, each in its own
session against the live ledger. Every scenario ends with the same invariant
sweep: entries sum to zero, no user account below zero, audit chain valid and
linear, two legs per transfer, no key mapping to two transfers.

| Scenario | What it does | What it proves |
|---|---|---|
| Overspend race | fund exactly N units, fire 2N debits of one unit | exactly N commit, the rest get a funds refusal, payer lands on zero |
| Opposite directions | 30 transfers A to B and 30 B to A at once | sorted lock order turns a would-be deadlock into a queue |
| Capture vs void | one authorisation, 10 captures and 10 voids racing | exactly one settlement wins, money moves once |
| 50 retries, one charge | 50 identical requests, one idempotency key | every caller gets the same transfer, one charge |
| Mixed workload | 48 workers: transfers, holds, captures, voids, retries, overdrafts | random schedule, fixed invariants |

```bash
curl -s localhost:8000/demo/scenarios | jq          # the catalog
curl -s -X POST localhost:8000/demo/scenarios/mixed | jq '.passed, .verdicts'
```

The API (`app/scenarios.py`), the UI and `tests/test_concurrency.py` call the
same functions, so the demo cannot drift from the tests.

### Two bugs these scenarios found

- **Forked audit chain.** Writers on different account pairs read the same audit
  tail and both chained onto it: 40 concurrent transfers produced 8 forks and
  `/audit/verify` failed. Fixed with a single chain writer (transaction-scoped
  `pg_advisory_xact_lock` on PostgreSQL, the write lock on SQLite).
- **Double settlement of one hold.** `SELECT ... FOR UPDATE` returned the copy
  already in the session identity map, still marked `held`, so 22 of 24
  concurrent captures "won" and the payee was credited 11 times. Fixed with
  `populate_existing` on the hold lock; both now have regression tests.

## Hold expiry, retries and migrations

- Holds carry `expires_at` (`ttl_seconds` on `POST /holds`, default
  `HOLD_TTL_SECONDS=900`). Capture refuses an expired hold with `409
  hold_expired`; `POST /admin/holds/sweep` (or `ledger.expire_due_holds`)
  releases it with a conditional `UPDATE ... WHERE status = 'held'`, so a
  capture, a void and a sweeper can race and exactly one wins.
- PostgreSQL serialization failures (`40001`) and deadlocks (`40P01`) are
  retried with bounded jittered backoff and counted in `/metrics` as
  `lock_retries` and `deadlock_retries`. Idempotent replays are counted too.
- The schema comes from Alembic (`migrations/`), run at startup
  (`app/migrate.py`). Baseline plus hold expiry plus the unique system-account
  index; `AUTO_MIGRATE=0` falls back to `create_all` for throwaway databases.
- `scripts/load_test.py` runs the mixed workload from several OS processes
  against a real database and checks the invariants afterwards:

```bash
python3 scripts/load_test.py --url postgresql+psycopg2://... --workers 4 --ops 40
```

## Deliberate tradeoffs

- **Derived balances, O(entries) per read.** One source of truth that can never
  disagree with history. A materialized balance cache is the known next step.
- **Alembic on every start.** Five revisions, run at startup; `AUTO_MIGRATE=0`
  falls back to `create_all` for throwaway databases.
- **SQLite serialises every write.** One process-wide lock, because SQLite has
  one writer anyway and per-pair locks let the audit chain fork. Real
  deployments run PostgreSQL, where row locks do the work.
- **The audit chain is a global serialisation point.** Correct, and the reason
  concurrent writers cannot fork it, but it caps write throughput. At scale the
  chain belongs in a single-writer outbox or per-shard chains.

## Run it

Docker (API + PostgreSQL + built UI):

```bash
docker compose up --build      # http://localhost:8000
```

Locally, SQLite:

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload  # http://127.0.0.1:8000  (UI + API)
```

Locally against PostgreSQL:

```bash
docker compose up -d postgres
export DATABASE_URL=postgresql+psycopg2://postgres:postgres@localhost:5432/ledgerline
uvicorn app.main:app --reload
```

Frontend dev server with hot reload:

```bash
cd frontend && npm install && npm run dev   # :5173, proxies the API to :8000
```

The dashboard seeds itself on first load (`POST /demo/seed`), so it is never an
empty screen. Set `DEMO_MODE=0` to remove the demo endpoints.

## Tests

```bash
pytest -q                                    # SQLite
DATABASE_URL=postgresql+psycopg2://... pytest -q   # PostgreSQL
```

44 tests, green on both engines. They assert behaviour, not mocks:

- double-entry conservation and the zero-sum invariant;
- a failed transfer leaves no trace (no entries, no audit row);
- retries charge once, key reuse with a new amount is `409`;
- the full hold/capture/void lifecycle, including partial capture and the
  single-capture rule;
- 20 threads debiting a 10-unit account: exactly 10 succeed, balance exactly 0;
- 8 threads racing on one idempotency key: every caller gets the same transfer,
  charged once, no crash;
- audit tampering is detected;
- all five concurrency scenarios pass with their verdicts (`test_concurrency.py`);
- the audit chain stays linear under 40 concurrent writers on different accounts;
- a second capture of the same hold is refused even when the session already
  loaded the hold as `held`;
- every HTTP status mapping (400 / 404 / 409 / 422) through `TestClient`.

## Repository layout

```
app/            FastAPI routes, ledger service, models, demo data
tests/          service-level and API-level suites
frontend/       React + Vite UI (4 screens, hand-written CSS, canvas flow map)
docs/screenshots/
Dockerfile      multi-stage: build the UI, serve it from FastAPI
docker-compose.yml
.github/workflows/ci.yml   ruff + pytest on SQLite and PostgreSQL + UI build
```

## Next

Authentication and per-user accounts; Alembic migrations; a materialized
balance cache with the same guarantees; hold expiry sweeper; a nightly
reconciliation report that recomputes every balance from entries.

## Status, honestly

- **87 tests pass** on SQLite and on PostgreSQL 16 (`pytest -q`). The original
  project shipped 36; the rest came with the concurrency, auth, integrity and
  ops work.
- `ruff check .` is clean.
- **Docker and CI are written but were never run here.** The compose file, the
  Dockerfile and the workflow exist; nothing in this README claims a green
  container build.
- The Postman collection in `docs/` is generated from the route table and has
  never been opened in Postman.
- Screenshots in `docs/screenshots/` are real captures of the running UI, not
  mockups.

## Where to read next

- `ARCHITECTURE.md` - the money path, the data model, the concurrency model.
- `SECURITY.md` - roles, tokens, lockout, tamper evidence, and the known limits.
- `INTERVIEW_NOTES.md` - twenty questions with the file and test that answers each.
- `DESIGN.md` - the design system the UI is built on.
- `EXPLAINER.md` - the same story in Hinglish, for explaining it out loud.
