# Interview notes - 20 sawaal, 20 jawab, har jawab ke saath file

Har jawab ke aage woh file ya test hai jahan proof hai. Interview mein "kaunsi
file" poocha jaaye toh turant dikha sakte ho.

**1. Double entry kyun?**
Balance ko "update" karna galat ho sakta hai - crash, bug, ya do writers.
Isliye har payment do rows likhta hai, ek debit ek credit, aur poore system ka
total hamesha zero. Balance store nahi hota, entries se SUM hota hai.
*File:* `app/ledger.py` (`balance_of`), *test:* `tests/test_ledger.py`

**2. Idempotency kaise kaam karta hai?**
Client ek key bhejta hai. Wahi key + wahi payload = purana result wapas, naya
charge nahi. Wahi key + alag amount = `409`. Unique constraint database mein
hai, isliye race mein bhi ek hi jeetega.
*File:* `app/ledger.py` (transfer), *test:* `tests/test_ledger.py::test_same_key_different_payload_conflicts`

**3. Same-key race mein 500 kyun nahi aata?**
Do threads ek saath check pass kar sakte hain. Isliye insert ke baad flush par
bhi `IntegrityError` pakadte hain, winner ko re-read karte hain aur wahi return
karte hain. Commit-time race bhi handle hota hai.
*File:* `app/ledger.py`, *test:* `tests/test_concurrency.py`

**4. Deadlock kaise roka?**
Accounts ko hamesha sorted id order mein lock karte hain. A→B aur B→A dono ek
hi order mein lock lenge, isliye opposite transfers queue ban jaate hain.
*File:* `app/ledger.py` (`_lock_accounts`), *test:* `tests/test_concurrency.py::test_opposite_directions_do_not_deadlock`

**5. Postgres aur SQLite dono par kaise chalta hai?**
Ek `_lock_accounts` helper: Postgres par `SELECT ... FOR UPDATE`, SQLite par
process-wide write lock. Baaki code same rehta hai.
*File:* `app/ledger.py`, *test:* poora suite dono par chalta hai

**6. Audit chain ka hash kya cover karta hai?**
`sha256(prev_hash | event_type | payload)`. Version 2 mein actor, role, auth
method aur request id bhi andar hain, isliye row ko doosre naam par shift nahi
kar sakte. Purani rows apne version ke rule se verify hoti hain.
*File:* `app/ledger.py` (`HASH_VERSION`, `append_audit`, `verify_audit`), *test:* `tests/test_integrity.py`

**7. Chain fork kaise nahi hota?**
Append ek single writer lock ke andar hota hai - `prev_hash` ek hi baar padha
jaata hai. Multi-worker ke liye DB advisory lock chahiye, ye SECURITY.md mein
likha hai.
*File:* `app/ledger.py`, *test:* `tests/test_integrity.py`

**8. History edit karne se kya hota hai?**
Triggers `UPDATE`/`DELETE` ko entries aur audit_log par reject karte hain. Demo
ka tamper button jaan-boojh kar plain SQL se ek payload badalta hai, phir
`/audit/verify` pehla mismatch dikhata hai.
*File:* `migrations/versions/*_integrity.py`, *test:* `tests/test_integrity.py::test_tamper_is_detected`

**9. Holds kya hain?**
Reservation jo paisa rok leta hai par entry nahi likhta. Capture par entries
likhte hain, void ya expiry par release. Expiry ke saath sweep endpoint bhi hai.
*File:* `app/ledger.py`, *test:* `tests/test_holds.py`

**10. Capture vs void race mein kya hota hai?**
Dono ek hi hold par race karein toh exactly ek jeetega, doosra `409` - hold ek
final state mein jaata hai.
*File:* `app/ledger.py`, *test:* `tests/test_concurrency.py::test_capture_vs_void_settles_once`

**11. Auth model kya hai?**
JWT access token 15 minute, refresh token 30 din, rotate hota hai; revoke hui
refresh dobara use ho toh poora family revoke. Password galat 5 baar = 15
minute lock (`423`).
*File:* `app/auth.py`, *test:* `tests/test_auth.py`

**12. Roles kaise enforce hote hain?**
Ek chhota `authorize(principal, action, account)` - scope check, aur customer
ke liye ownership check. Customer `/audit` aur `/metrics` par `403` paata hai.
*File:* `app/security.py`, *test:* `tests/test_auth.py::test_role_matrix`

**13. Customer doosre ke account mein pay kar sakta hai?**
Haan, credit kar sakta hai - par us account ko padh ya debit nahi sakta. Payee
ko payer ki book dekhne ki zaroorat nahi.
*File:* `app/security.py`, *test:* `tests/test_auth.py`

**14. API key kaise kaam karti hai?**
Ek baar dikhti hai, hash store hota hai, role fix hota hai aur scope us role se
zyada nahi ho sakta. Revoke by id, last used record hota hai.
*File:* `app/auth.py`, `app/roles.py`, *test:* `tests/test_auth.py`

**15. Request id kahan se aata hai?**
Incoming `X-Request-ID` honour hota hai warna generate hota hai; wahi id audit
row, log line aur response header mein jaata hai. Isliye screen ka receipt ek
chain line tak trace ho jaata hai.
*File:* `app/observability.py`, *test:* `tests/test_ops.py`

**16. Frontend API layer kya karta hai?**
Typed fetch wrapper: bearer token memory se, `401` par ek transparent refresh
aur wahi request replay. Isliye 15 minute baad user ko dobara login nahi karna
padta.
*File:* `frontend/src/api.ts`, *file:* `frontend/src/auth.ts`

**17. UI kaunse numbers dikhata hai?**
Sirf API se aaye numbers. Deck har write ke baad dobara fetch karta hai; koi
view apna balance nahi rakhta.
*File:* `frontend/src/App.tsx`, `frontend/src/views/Deck.tsx`

**18. Design system kyun banaya?**
Ek hi file (`design/tokens.css`) mein rang hain, baaki sab variables use karta
hai - isliye restyle ek jagah se hota hai aur "purple gradient" wali cheezein
grep se pakdi jaati hain.
*File:* `DESIGN.md`, `frontend/src/design/tokens.css`

**19. Tests kitne hain aur kya cover karte hain?**
87 tests, das files: ledger, holds, api, auth, concurrency, integrity,
migrations, ops. SQLite par aur PostgreSQL 16 par same suite green.
*File:* `tests/`, `pytest.ini`

**20. Isme kya galat tha jo tumne khud pakda?**
Teen cheezein: (a) same-key race flush par 500 de raha tha - commit par bhi
catch karna pada; (b) audit chain do writers se fork ho sakti thi - single
writer lock add kiya; (c) design system mein `tokens.css` pehle import ho raha
tha isliye login white-on-yellow dikha - screenshot ne pakda, import order
badla. Interview mein yahi sabse accha jawab hai: bug apne code mein mila aur
test uske saath aaya.
*File:* `tests/test_concurrency.py`, `tests/test_integrity.py`, `frontend/src/main.tsx`
