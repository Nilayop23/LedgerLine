# Architecture

Ledgerline is three layers with one rule: money is only ever written by the
ledger module, and every write leaves two entries and one audit row.

```
 React SPA (Vite, no UI library)
   |  fetch, bearer access token, X-Request-ID returned on every response
   v
 FastAPI routers (app/main.py)
   |  authenticate -> authorize -> validate -> call a service
   v
 services            app/ledger.py      money, holds, audit chain, invariants
                     app/auth.py        users, tokens, refresh families, lockout
                     app/security.py    principal, roles, scopes, ownership
                     app/observability.py  request ids, timings, counters
                     app/demo.py        demo seed and the concurrency scenarios
   v
 SQLAlchemy models (app/models.py) -> PostgreSQL 16 or SQLite
   |
 Alembic migrations (migrations/versions, five revisions)
```

## The money path

`POST /transfers` in order:

1. Authenticate the bearer token or API key, build a `Principal`.
2. Authorize: the caller needs `transfers:create`; a customer may only spend
   from an account they own.
3. Look up the idempotency key. Same key + same payload returns the stored
   transfer with `200`-style semantics (the row already exists). Same key +
   different payload is `409`.
4. Lock both accounts in sorted id order (`SELECT ... FOR UPDATE` on
   PostgreSQL; one process-wide write lock on SQLite). Sorted order is what
   makes opposite-direction transfers a queue instead of a deadlock.
5. Read both balances from the entries (never from a stored column), check
   funds, insert the transfer row and the two entries.
6. Append one audit row: `sha256(prev_hash | event_type | payload)` with
   `hash_version = 2`, which also covers actor, role, auth method and request
   id. A single writer lock serialises appends so the chain cannot fork.
7. Commit. If the idempotency insert loses a same-key race at flush or commit,
   re-read the winner and return it - never a 500.

Holds follow the same path with `status = 'held'` and no entries yet; capture
writes the entries, void and expiry release the reservation. `expires_at` plus
`POST /admin/holds/sweep` release abandoned holds.

## Data model

| table | why it exists |
|---|---|
| `accounts` | name, currency, owner, `is_system`; balance is derived |
| `entries` | append-only double-entry rows; sum over all rows is zero |
| `transfers` | one row per operation: amount, status, idempotency key, hold link, expiry |
| `audit_log` | hash-linked, append-only; `hash_version` says what the hash covers |
| `users` | email, argon2/bcrypt hash, role, failed logins, lockout window |
| `refresh_tokens` | rotation families: one row per issued token, revoked on use |
| `api_keys` | hashed key, role, scope ceiling, last used |

Append-only is enforced in the database, not only in Python: triggers reject
`UPDATE`/`DELETE` on `entries` and `audit_log`.

## Concurrency model

* Per-account row locks, always taken in sorted id order.
* One writer at a time for the audit chain, so `prev_hash` is never read twice.
* Same-key races resolve at the unique constraint, then re-read.
* The scenario runner (`app/demo.py`) proves each of these with real threads
  against the real API code path, then re-checks the invariants: entries sum to
  zero, no negative balance, linear chain, two legs per transfer, no key charged
  twice.

## Request lifecycle

Every response carries `X-Request-ID` (incoming value honoured, else generated).
That id goes into the audit row, the log line and the `Access-Control-Expose`
header, so a receipt on screen can be traced to one line of the chain. Timings
and status counters feed `GET /metrics`.

## Frontend

```
frontend/src/
  App.tsx              shell, hash routing (#deck #lab #race #audit), role-aware nav
  auth.ts              token storage, session user, role helpers
  api.ts               typed fetch wrapper, one transparent refresh-and-replay
  design/tokens.css    the only file allowed to contain a colour
  design/primitives.tsx  Button, Field, Stamp, HashText, Tally
  views/               Deck, TransferLab, RaceLab, AuditView, Login
  components/          FlowCanvas, Toasts, icons
```

Views never keep a balance of their own: every number on screen comes from an
API response, and the deck re-reads after each write.

## Running it

```
pip install -r requirements.txt
uvicorn app.main:app --reload          # migrations run on startup
cd frontend && npm install && npm run build

DEMO_MODE=1 DEMO_PASSWORD=... uvicorn app.main:app   # demo logins + seed + scenarios
python -m pytest -q                                  # 87 tests on SQLite
DATABASE_URL=postgresql://... python -m pytest -q    # same suite on PostgreSQL 16
```

Docker and CI files exist but were never run in this environment; see the
README's status section.
