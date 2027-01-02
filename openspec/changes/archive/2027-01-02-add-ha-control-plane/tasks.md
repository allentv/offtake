# Tasks

## 1. Conditional-write helper and probe (design D1)

- [x] 1.1 Add `create_if_absent` and `update_if` to the store helper beside
  `src/offtake/artifacts.py` (filesystem: `O_CREAT|O_EXCL` and
  content-hash check under `flock` + atomic `os.replace`; `s3://`:
  `PutObject` with `If-None-Match: *` / `If-Match: <etag>`), verifying
  the locked boto3 version passes those headers (bump boto3 within the
  approved list only if it does not). Verify with unit tests against both
  backends covering the 412/conflict outcomes.
- [x] 1.2 Add the `update(key, fn)` read-conditional-write retry loop with a
  distinct conflict error after bounded retries. Verify with a test where
  two independent handles update one record concurrently from the same
  read version: exactly one write persists and the loser re-reads the
  winner's value (no lost update).
- [x] 1.3 Add the boot capability probe that proves the configured store
  honors conditional writes and fails closed with an actionable error
  naming the operation otherwise. Verify with a stub that overwrites
  despite the condition (probe refuses to start, message names the
  failing operation) and with the filesystem backend (probe passes).

## 2. Sessions, throttle counters, and OIDC state (design D2; login delta)

- [x] 2.1 Move sessions from the `_SESSIONS` dict (`src/offtake/auth.py:41`)
  to `<root>/control-plane/sessions/<token>.json` records: create on
  sign-in, one store read per authenticated request with
  best-effort delete of expired keys, delete on logout; cookie format and
  `OFFTAKE_SESSION_TTL` semantics unchanged. Verify with a two-process
  test sharing one store: sign in through process A, an authenticated
  request through process B succeeds; logout through A then a request
  through B is unauthenticated; expired token is unauthenticated on both.
- [x] 2.2 Move the failed-attempt counters (`auth.py:43`) to store records
  updated through `update()` (D1), and route all three throttle call
  sites (`webapi/auth.py` login, device-request, workload-token) through
  them. Verify with a two-process test: failures spread across A and B
  reach the limit once, and further attempts get 429 on either process
  during the cool-down; a clean sign-in still clears the key.
- [x] 2.3 Move OIDC sign-in state (`_AUTH_REQUESTS`, `src/offtake/oidc.py:56`)
  to store records honoring the existing `AUTH_REQUEST_TTL`, keeping the
  discovery/JWKS caches process-local. Verify with a two-process test:
  authorize through A, callback through B establishes the session; a
  consumed or expired state fails through either process.

## 3. Pending device registrations (design D2; dev-proxy delta)

- [x] 3.1 Move `_PENDING` (`src/offtake/grants.py:43`) to TTL-bound store
  records, keeping the TTL/expiry semantics and pruning, with the decide
  step as an `update()` so a concurrent decide yields one winner (loser
  maps to 409 at the route as today). Verify with a two-process test:
  create through A, poll and approve through B completes the grant within
  TTL; denial and expiry behave as before on either process.

## 4. Approval decisions (design D3; prod-apply delta)

- [x] 4.1 Rewrite `approvals.decide` as a `update()` read-check-write and
  delete `_lock`; keep `NotFound`/`AlreadyDecided` mappings and make the
  lazy-create fallback use `create_if_absent`. Verify with a two-process
  test: concurrent approve and reject for one pending run produce exactly
  one 200 with the decision recorded and one 409 `already_decided`;
  sequential double-decision and all existing approval tests still pass.

## 5. Audit sequence allocation (design D4; audit delta)

- [x] 5.1 Replace the SQLite read-last/insert under `_WRITE_LOCK`
  (`src/offtake/audit.py:171`) with the position-keyed protocol: list,
  candidate = max+1 with that position's hash as `prev_hash`,
  `create_if_absent("audit/<seq>.json")`, bounded retry on conflict;
  retention, query, and `verify` reading stay unchanged. Verify with a
  two-process test appending concurrently: sequence positions are
  strictly increasing with no gaps or duplicates, and `offtake audit
  verify` exits 0; existing audit tests pass on both backends.

## 6. Develop per-identity serialization (design D5; develop delta)

- [x] 6.1 Add the per-identity store lease
  (`leases/develop/<subject>.json`, create-if-absent, TTL greater than
  the 120s maximum execution plus margin, stealable when expired,
  released on completion) with acquisition retry inside the caller's
  existing timeout window; remove the `_LOCKS` dict and keep the
  per-process `_SLOTS` semaphore. Verify with a two-process test: one
  developer's concurrent previews handled by different processes
  serialize with no warehouse single-writer lock error, a second
  developer proceeds in parallel, and a stalled holder still yields the
  504 `execution_timeout` envelope.

## 7. Role, grant, and credential mutations (design D6; control-plane-state delta)

- [x] 7.1 Move `rbac.set_role`/`revoke_role` to the `update()` loop,
  running the `LastAdminConflict` checks inside it; reads stay fresh per
  request. Verify with a two-process test: concurrent role changes on
  one subject lose no acknowledged write, and the last-admin guard still
  refuses from both processes.
- [x] 7.2 Move `grants.put`/`revoke` to the `update()` loop. Verify with a
  two-process test: a revoke on process A is not overwritten by a
  concurrent write on B, and a signed request against the revoked grant
  is rejected through either process.
- [x] 7.3 Move `CredentialStore.issue`/`revoke`/`rotate` to the `update()`
  loop and make `validate`'s `last_used_at` write conditional and
  best-effort (precondition failure logs, never raises). Verify with a
  two-process test: a revoke on A survives a concurrent validate-write
  on B, and the revoked token fails validation through either process
  immediately.

## 8. Integration verification

- [x] 8.1 Assemble one two-process end-to-end test sharing a single store
  root that walks the spec'd flows across processes in sequence —
  sign-in, throttled login, OIDC round trip, device login, approval
  decision, audit append + verify, develop preview — and asserts the
  login, dev-proxy, prod-apply, audit, and develop delta scenarios hold
  when each step is handled by the "other" process.
- [x] 8.2 Sweep every shared-state write site in proposal.md's Impact list
  for unconditional writes or leftover load-bearing process-local locks
  (grep for `threading.Lock` usage over store-backed records and for
  bare `put`/`_write` calls) and confirm each mutation goes through
  `update()`/`create_if_absent`. Verify the sweep report is empty of
  exceptions.
- [x] 8.3 Run the full existing suite with one process (single-replica
  parity: every pre-existing test passes unchanged) and confirm no new
  runtime dependency entered `pyproject.toml`/`uv.lock`.

## Workflow follow-up

- Apply this change only after `add-durable-control-plane-state` is
  applied and archived (declared dependency), per the project's OpenSpec
  workflow; reconcile design D4's audit key layout with that change's
  design D4 before audit work (task group 5) starts.
- Phase 2 (recorded in proposal.md): open the separate follow-up change
  for replica defaults, PDB, drain/readiness, two-replica e2e acceptance,
  `k8s-deployment` delta, and docs, then archive both per project
  workflow.