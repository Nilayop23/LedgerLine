# Ledgerline - Kaise Bana (Hinglish Explainer)

Interview mein har line ka "kyun" poochhenge. Ye wohi answers hain, chhote
jawab mein, aur har jawab ke saath woh file jahan proof hai.

## 1. Double-entry kyun?

Ek account ka balance "update" karna risky hai: crash ya bug mein balance
galat ho jata hai, aur pata bhi nahi chalta. Isliye har payment ke DO rows
likhte hain: ek account se minus, doosre mein plus. Poore system ka total
hamesha zero. Balance kabhi store nahi karte, entries se SUM karke nikaalte
hain. Agar kabhi total zero nahi hai, matlab corruption hai, turant pakda
jayega. Ye 500 saal purana accounting rule hai, aaj bhi har bank use karta hai.

## 2. Idempotency kyun?

Client ne "pay" dabaya, timeout ho gaya. Pata nahi payment hua ya nahi.
Client retry karega. Agar hum dobara charge kar dein toh user ka paisa
double gaya. Solution: client har request ke saath ek unique key bhejta hai
(jaise UUID). Server pehle check karta hai: ye key pehle aayi? Haan, aur
same request thi, toh purana result wapas do, naya charge mat karo. Haan,
par request alag thi (same key, alag amount), toh 409 Conflict, matlab key
galati se reuse hui. Database mein unique constraint hai, toh race mein bhi
ek hi succeed karega. Code do jagah check karta hai: request ke start mein
aur flush ke waqt bhi, kyunki do threads ek saath check pass kar sakte hain.

## 3. Concurrency / locking kyun?

Account mein 10 rupaye hain, aur 20 parallel requests 1-1 rupaya nikaalna
chahte hain. Bina lock ke: sabne balance 10 padha, sabne "haan enough hai"
bola, 20 nikal gaye, balance -10. Overspend. Solution: balance padhne se
PEHLE account rows ko lock karo (PostgreSQL: SELECT ... FOR UPDATE). Locks
hamesha sorted order mein lo, warna do transfers ek doosre ka wait karte
rah sakte hain (deadlock). SQLite mein row locks nahi hote, isliye wahan
code ek process-level mutex use karta hai (isliye SQLite mode single process
ke liye hai). Test mein 20 threads 10 rupaye pe race karte hain: exactly 10
succeed, 10 reject, final balance exactly 0.

## 4. Audit log with hash chain kyun?

Bank ko poochna padta hai: "ye balance kab, kyun, kisne badla?" Normal log
ko koi edit kar sakta hai. Hash chain mein har event ka hash pichle event ke
hash ke saath juda hai. Koi purana row badlega toh uske baad ke saare hashes
tut jayenge, aur /audit/verify pakad lega. Ye wahi idea hai jo blockchain
use karta hai, par simple tarike se, koi crypto-currency nahi.

## 5. Amount integer (paise) mein kyun, float nahi?

0.1 + 0.2 float mein exactly 0.3 nahi hota. Paise ke saath rounding errors
kabhi nahi chahiye. Isliye sab kuch integer minor units mein (100 = 1 rupaya).

## 6. Balance store kyun nahi karte?

Kyunki do "sources of truth" kabhi sync se bahar ho sakte hain. Entries hi
sach hain; balance sirf unka SUM hai. Ek hi sach, kabhi mismatch nahi.
Speed chahiye toh SUM ke upar index ya cache laga sakte hain, par sach
entries hi rahengi.

## 7. Holds: authorize alag, capture alag (Day 2)

Card payment do kadam leta hai: pehle paisa reserve hota hai, baad mein
actual charge. Isliye `hold` paisa payer ke account se nikaal ke ek system
account `HOLD:INR` mein daal deta hai, transfer ka status `held` hota hai.
Fayda: payer ka available balance turant kam dikhta hai, double spend nahi
ho sakta, par payee ko abhi paisa nahi mila.

`capture` tab HOLD se payee ko paisa bhejta hai. Agar capture amount hold se
kam hai, toh bacha hua paisa usi transaction mein payer ko wapas (auto
release). `void` poora paisa wapas kar deta hai. Do capture kabhi nahi ho
sakte: hold ka status `held` hona chahiye, aur capture aur void dono apni
idempotency key lete hain. Yahi reason hai ki system ka `HOLD:INR` account
`/metrics` mein `held_volume_minor` ke roop mein dikhta hai.

## 8. Statement mein running balance kaise? (Day 3)

Har entry ka "uske baad ka balance" chahiye. Naive tarika: har row ke liye
alag SUM query, matlab N+1 queries. Isliye ek hi SQL window function:
`SUM(amount) OVER (ORDER BY created_at, id)`. Ek query, ek scan, aur running
balance ledger ki apni truth se aata hai, kisi stored column se nahi.
`/accounts/{id}/statement` CSV bhi deta hai, `?format=csv`.

## 9. UI control room kyun? (Day 4)

UI dikhane ke liye nahi hai, prove karne ke liye hai. Chaar screens, chaar
guarantees:

- **Command deck**: accounts, live balances, total zero. Agar total zero
  nahi hai toh double-entry toot gaya.
- **Transfer lab**: ek hi request do baar bhejo. Doosri baar same id aata
  hai, ek hi receipt, "charged once" badge. Same key, naya amount, toh 409.
  Neeche dono legs dikhte hain: -450 aur +450, sum 0.
- **Scenario lab**: paanch concurrency scenarios, ek ek karke chalao. Har ek
  asli threads pe chalta hai aur apne verdicts dikhata hai: overspend,
  opposite directions, capture vs void, 50 retries, mixed workload.
- **Audit chain**: blocks jude hue hashes ke saath. "Tamper" dabao, ek row
  badal jata hai, aage ke saare blocks red, verify fail.

Screenshots repo ke `docs/screenshots/` mein hain, aur README mein lage hain.
UI ab ek ledger-paper design system par hai: ek hi file mein rang, index-card
accounts, torn till-slip receipts, aur rubber stamps.

![Command deck](docs/screenshots/deck.jpg)

![Transfer lab](docs/screenshots/transfer-lab.jpg)

![Scenario lab](docs/screenshots/scenario-lab.jpg)

![Race lab, mixed workload](docs/screenshots/race-lab.jpg)

![Audit chain, tampered](docs/screenshots/audit-chain.jpg)

## 10. Paanch concurrency scenarios (Day 6)

Ek race ek hi cheez prove karti hai, isliye paanch hain. Sab server pe real
threads se chalte hain, barrier pe ek saath release hote hain, aur har run ke
baad wahi invariants check hote hain: entries ka sum zero, koi user account
negative nahi, audit chain linear, har transfer ke do legs, ek key pe ek hi
charge.

- **Overspend race**: N units fund, phir 2N debits. Exactly N pass, baaki
  funds error se reject, payer zero pe.
- **Opposite directions**: 30 transfers A se B aur 30 B se A ek saath.
  Deadlock nahi hota kyunki account rows sorted id order mein lock hote hain.
- **Capture vs void**: ek hold pe 10 capture aur 10 void. Exactly ek settle,
  baaki ko 409.
- **50 retries, one charge**: 50 same-key requests. Sabko same transfer id,
  ek hi charge.
- **Mixed workload**: 48 workers transfers, holds, captures, voids, retries
  aur jaan bujh ke overdraft karte hain. Schedule random, invariants fixed.

Inhi scenarios ne do asli bugs pakde, aur yahi interview ka best story hai:

1. **Audit chain fork.** Alag accounts pe likhne wale do transfers ek hi tail
   row padh ke usi pe chain kar dete the. 40 concurrent transfers pe 8 forks
   bane aur `/audit/verify` false ho gaya. Fix: chain ka ek hi writer
   (PostgreSQL pe transaction advisory lock, SQLite pe write lock).
2. **Double capture.** Hold row lock ke baad bhi session ke identity map se
   purana "held" status wapas aa raha tha, toh 24 concurrent captures mein se
   22 "win" kar gaye aur payee ko 11 baar paisa mila. Fix: lock ke saath
   `populate_existing`, plus regression test.

Dono bugs ke regression tests `tests/test_concurrency.py` mein hain, aur
`README.md` ke "Concurrency scenarios" section mein likhe hain.

## 11. /metrics aur /audit/verify kis liye? (Day 3)

Ops ko ek line mein poora health chahiye. `/metrics` deta hai: accounts,
transfers by status, settled volume, held volume, audit events, aur sabse
important `system_balance_minor` jo hamesha 0 hona chahiye, aur
`audit_chain_valid`. Monitoring isi ko scrape karega. `/audit/verify` poora
chain dobara compute karta hai, tamper ke baad false deta hai.

## 12. Docker aur CI kyun? (Day 5, Day 6)

Ek image API aur built UI dono serve karta hai: multi-stage build mein pehle
Node se Vite build hota hai, phir Python 3.12 image mein sirf `dist` copy
hota hai. Do containers nahi, CORS ki jhanjhat nahi. Compose mein PostgreSQL
healthcheck ke saath aata hai, app tab start hoti hai jab DB ready ho.

CI har push pe teen cheezein chalata hai: `ruff check`, `pytest` SQLite pe,
`pytest` asli PostgreSQL service pe, aur UI ka `tsc` + build. Do dialects
test karne ka matlab: SQLite local dev ke liye, Postgres production ke liye,
aur dono pe same behaviour.

## 13. Auth aur roles kyun? (Naya)

Pehle ledger khula tha - koi bhi kuch bhi kar sakta tha. Asli product mein
"kaun hai" aur "kya kar sakta hai" alag sawaal hain, isliye do layer:

- **Kaun hai**: email + password se JWT access token (15 minute) aur refresh
  token (30 din). Refresh rotate hota hai: purana token mar jata hai, naya
  milta hai. Koi purana token dobara use kare toh poora family revoke -
  chori hua token isi tarah pakadta hai. Paanch galat password = 15 minute
  lock, `423` response.
- **Kya kar sakta hai**: teen roles. Admin sab kuch, customer apne account
  se pay kar sakta hai par doosre ka account padh ya debit nahi, auditor
  sirf padhta hai. Poora decision ek chhoti file mein hai
  (`app/security.py`), taaki review mein ek nazar mein dikhe.
- **API key**: ek baar dikhti hai, hash store hoti hai, aur uska scope us
  role se badi nahi ho sakti jisme issue hui - customer key kabhi admin
  nahi ban sakti.

Audit row ab actor, role, auth method aur request id bhi hash karta hai
(`hash_version = 2`), isliye row ko doosre naam par shift nahi kar sakte.
Purani rows apne version ke rule se verify hoti hain.

UI bhi role ke hisaab se badalta hai: customer ko audit chain dikhta hi
nahi, auditor ko koi likhne wala button nahi.

## 14. Maine kya nahi kiya (aur kyun)

Interviewer yahi poochta hai, isliye saaf bolna:

- **Rate limiting nahi hai.** Login par lockout hai, par per-IP ya per-key
  throttle nahi. Production mein app ke aage wo layer chahiye.
- **Audit chain ka writer lock process-local hai.** Ek worker par sahi hai;
  kai workers par advisory lock ya single writer process chahiye. Ye
  SECURITY.md mein likha hai, chhupaya nahi.
- **Refresh token hash hota hai, encrypt nahi.** 256-bit random string guess
  karna practically impossible hai, isliye hash kaafi hai - par ye tradeoff
  hai, soch kar liya.
- **Multi-currency FX nahi.** Currency mismatch reject hota hai, conversion
  nahi karte. Sahi design: alag FX transfer do legs ke saath, rate audit
  event mein.
- **Sharding nahi.** Single database, single writer per account row. Scale
  pe account id se partition, ya per-account queue.
- **Event sourcing nahi.** Entries append-only hain, par state tables bhi
  hain. Full event sourcing mein replay se state banti hai, par complexity
  zyada, isliye nahi.
- **SQLite mode single process hai.** Row locks nahi hote, isliye mutex.
  Production Postgres hai.
- **Docker aur CI likhe hain, chalaye nahi.** File exist karti hai, par main
  ye nahi kahunga ki container build green hai.

## 15. Demo script (90 second)

1. `uvicorn app.main:app`, browser mein `127.0.0.1:8000`. Login screen
   dikhao: `admin@ledgerline.local`. Bolo: teen roles hain.
2. Deck: settled volume, held amount, aur "balanced - sum of entries = 0".
3. Transfer lab: "Send twice, same key" dabao. Do receipt, ek hi transfer
   id, ek hi request id, POSTED aur REPLAYED. Bolo: charged once.
4. Transfer lab: "Reuse key, new amount" dabao. 409 receipt, red stamp.
   Bolo: client bug pakda, paisa nahi gaya.
5. Transfer lab: hold, capture karo, phir void karo. HOLD account dikhao.
6. Race lab: "Capture vs void" chalao. Ek committed, 19 refused, verdicts
   green. Bolo: hold row arbitration point hai.
7. Race lab: "Mixed workload" chalao. 48 workers, random ops, phir bhi
   invariants green.
8. Audit: CHAIN VALID stamp dikhao, phir Tamper dabao - stamp crimson ho
   jata hai, blocks red, `/audit/verify` false.
9. Terminal: `pytest -q` se 87 tests green.

## Files ka map

- `app/models.py` - tables: accounts, transfers, entries, holds (transfers
  with status), idempotency_keys, audit_log
- `app/ledger.py` - dimaag: post_transfer, hold, capture, void, locking,
  idempotency, audit chain, statement window function, metrics
- `app/main.py` - FastAPI endpoints (transfers, holds, statement CSV, audit,
  metrics, demo seed/tamper)
- `app/db.py` - engine, session, PostgreSQL/SQLite switch
- `app/auth.py` - users, JWT access token, refresh rotation, lockout, API keys
- `app/security.py` - Principal, roles, scopes, ownership check (ek chhoti file)
- `app/roles.py` - teen roles aur unke scope ceiling
- `app/observability.py` - request id, timings, counters
- `app/demo.py` - paanch concurrency scenarios, verdicts aur invariants
- `tests/test_ledger.py` - 6 core tests (double-entry, idempotency, race,
  audit chain)
- `tests/test_holds.py` - 12 tests (hold, partial capture, void, double
  capture, currency)
- `tests/test_api.py` - 20 tests (endpoints, CSV, metrics, verify, demo)
- `tests/test_auth.py` - 19 tests: login, lockout, refresh rotation aur reuse,
  role matrix, API keys, ownership
- `tests/test_integrity.py` - 7 tests: constraints, triggers, hash versions,
  reversal, reconcile
- `tests/test_ops.py` - 6 tests: health, readiness, request id, metrics
- `tests/test_migrations.py` - 2 tests: schema from Alembic, no data loss
- `tests/test_concurrency.py` - 15 tests: paanch scenarios plus regression
  tests (chain fork, double capture, same-key races)
- `migrations/versions/` - paanch Alembic revisions
- `frontend/src/` - React + Vite control room (login plus 4 screens, hash
  routing, keyboard 1-4, canvas money flow)
- `frontend/src/design/tokens.css` - poore UI ke rang ek hi file mein
- `DESIGN.md`, `ARCHITECTURE.md`, `SECURITY.md`, `INTERVIEW_NOTES.md` -
  design rules, money path, security model, aur 20 interview sawaal
- `Dockerfile`, `docker-compose.yml` - one image, API plus UI
- `.github/workflows/ci.yml` - ruff, pytest on SQLite and PostgreSQL, UI build
