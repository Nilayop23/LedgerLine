# Security

What this ledger protects, how, and where the edges are. Everything here is
implemented in `app/auth.py`, `app/security.py` and `app/observability.py`, and
covered by `tests/test_auth.py` and `tests/test_ops.py`.

## Who can do what

Three roles. Authorization is a scope check plus, for customers, an ownership
check on the account being read or spent from.

| surface | admin | customer | auditor |
|---|---|---|---|
| `/accounts`, `/transfers` (read) | yes | own accounts only | yes |
| `POST /transfers`, `/holds`, capture, void | yes | from own accounts | no |
| `POST /accounts` | yes | no | no |
| `/audit`, `/audit/verify`, `/metrics` | yes | no (403) | yes |
| `/demo/*`, `/admin/*`, `/auth/api-keys` | yes | no | no |

A customer can pay into any account, but cannot read or debit one they do not
own. That is deliberate: the payee of a transfer needs no visibility into the
payer's book.

## Authentication

* **Access token**: signed JWT (HS256), 15 minutes by default
  (`ACCESS_TOKEN_TTL_SECONDS`), carries user id, role, scopes and `jti`.
* **Refresh token**: opaque random string, 30 days
  (`REFRESH_TOKEN_TTL_SECONDS`), stored hashed, one row per issued token.
  Refresh rotates: the old row is revoked and a new one issued. Reuse of a
  revoked token revokes the whole family, which is what catches a stolen
  refresh token.
* **Lockout**: after `MAX_FAILED_LOGINS` (default 5) bad passwords the account
  is locked for `LOCKOUT_SECONDS` (default 900) and login returns `423`. A
  successful login clears the counter.
* **API keys**: issued per user, shown once, stored hashed, role fixed at
  issue time and scopes capped by that role - a customer key can never carry
  `admin`. Revocable by id, `last_used_at` recorded.
* **Logout** revokes the presented refresh token.

The browser keeps the access token in memory and the refresh token in
`sessionStorage`, so a stolen page cannot silently keep a session, and one
transparent refresh-and-replay covers a 15-minute expiry without dropping the
user's work.

## Tamper evidence

Each audit row is `sha256(prev_hash | event_type | payload)` with
`hash_version = 2`. Version 2 additionally binds the actor, the actor's role,
the auth method and the request id, so a row cannot be re-attributed without
breaking the hash. Older rows stay verifiable because the version travels with
the row: verification hashes each row under the rules its own version names.

`entries` and `audit_log` reject `UPDATE` and `DELETE` at the database level via
triggers, so the API is not the only thing standing between history and an
edit. `POST /demo/tamper` (demo mode, admin only) rewrites one payload with a
plain SQL update on purpose, and `/audit/verify` then reports the first
mismatch - a working demonstration, not a vulnerability.

## Secrets and data handling

* Passwords are hashed with the configured scheme and never logged, echoed or
  written to an artifact.
* JWT secret comes from `JWT_SECRET`. When it is unset the app uses a
  development default that is committed on purpose so a local demo boots with
  no setup. `check_production_config()` runs at import: with `APP_ENV=production`
  the app refuses to start if `JWT_SECRET` is missing, is the development
  default, contains `change-me`, or is shorter than 32 characters, and it also
  refuses `DEMO_MODE` other than `0`. A misconfigured container fails at boot
  instead of running with a known secret.
* `DEMO_MODE` gates the seed, the scenario runner and the tamper button. With
  `DEMO_MODE` off, `/demo/*` returns `404` and demo logins are not created.
* Errors return a code and a short message; stack traces and SQL stay in the
  server log.
* Every response carries `X-Request-ID`; the same id is in the audit row, so
  support can join a user report to one chain entry.

## Known limits, stated plainly

* **No rate limiting.** Login has lockout, but there is no per-IP or per-key
  request throttle. A real deployment puts one in front of the app.
* **The audit chain writer lock is process-local.** Correct for one worker;
  with several workers the chain needs a database-level advisory lock or a
  single writer process.
* **Bearer tokens, no cookies**, so there is no CSRF surface, but also no
  automatic session for server-rendered pages.
* **Refresh tokens are hashed, not encrypted.** Anyone with the database and
  the ability to guess a 256-bit random string still cannot use one.
* **Docker and CI were never executed here.** The files exist; the claim stops
  at "written".

## What a review should check first

1. `tests/test_auth.py` - lockout, refresh rotation and reuse, role matrix.
2. `tests/test_ops.py` - request ids, metrics counters, health and readiness.
3. `app/security.py` - the whole authorization decision is one small module.
4. `migrations/versions/*_auth_rbac.py` and `*_integrity.py` - the constraints
   and triggers that back the Python checks.
