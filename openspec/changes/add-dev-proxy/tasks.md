# Tasks

## 1. Dependencies and cross-change seams

- [ ] 1.1 Add `PyJWT` with its `[crypto]` extra (`cryptography`) to
  `pyproject.toml`/`uv.lock` and amend the stdlib-first line in `AGENTS.md`
  to name it explicitly alongside add-login's PyJWT amendment — verify:
  `uv sync` succeeds and the existing gate command still passes.
- [ ] 1.2 Confirm the add-login guard seam: device-request routes live
  under `/api/auth/*` (already exempt) and coordinate with the add-login
  owner (via Main) that `GET /api/version` joins its exemption list —
  verify: a guard unit test in 2.4 asserts `/api/version` returns 200
  without a session, so the seam is executable, not assumed.

## 2. Server: device grants, version pin, and routes

- [ ] 2.1 Implement the grant store (JSON file, atomic write, `revoked`
  flag, subject binding) in the server — verify: unit tests cover create,
  lookup, revoke, restart-survival, and atomic-write failure handling.
- [ ] 2.2 Add `POST /api/auth/device-requests` (create pending),
  `GET /api/auth/device-requests/{request_id}` (poll: pending/approved/
  denied/expired), and session-authenticated approve/deny handlers —
  verify: route tests assert approval binds the session subject, denial
  and expiry create no grant, and approve without a session returns the
  standard 401 envelope.
- [ ] 2.3 Add `GET /api/auth/devices` (list own grants) and
  `DELETE /api/auth/devices/{device_id}` (revoke) — verify: route tests
  cover list, self-revoke, and revoked-grant lookup returning no active
  grant.
- [ ] 2.4 Add `GET /api/version` returning `{"dbt_version": ...}` from
  `OFFTAKE_DBT_VERSION` (null when unset) and exempt it in the auth
  guard — verify: a route test asserts 200 with a pin, 200 with null, and
  200 without a session; compose sets `OFFTAKE_DBT_VERSION` to the runner
  image's dbt version — verify with a compose config check.

## 3. Request signatures and fresh role resolution

- [ ] 3.1 Implement canonical request signing (JWT claims: device_id,
  method, path, body_sha256, ts; `X-Offtake-Device-Auth` +
  `X-Offtake-Device-Id`) in a shared module used by CLI and server —
  verify: round-trip unit tests pass, and negative tests reject a
  tampered body/path, an unknown key, and a timestamp outside ±30 s with
  the 401 envelope.
- [ ] 3.2 Wire signature verification into the guard: valid signature →
  grant → subject → roles resolved fresh via the add-rbac seam per
  request; revoked/unknown grant → standard 401 envelope — verify: unit
  tests show a role change between two requests is honored on the second
  request with no re-login, and a revoked grant 401s on the very next
  request.

## 4. CLI: `offtake dev login`

- [ ] 4.1 Implement local device state (keypair generation, state dir
  0700 under `OFFTAKE_DEV_STATE_DIR`, key file 0600, `identity.json`
  holding only device_id/subject/endpoint/public key) — verify: unit
  tests assert file permissions and that no token/role/warehouse-credential
  fields exist in the state.
- [ ] 4.2 Implement the login flow (create pending request → open
  `approval_url` → poll → persist identity record) plus `dev` subcommand
  wiring in `build_parser()` — verify: integration test with a stubbed
  server covers approval success (exit 0), denial (exit 2, message),
  expiry (exit 2), and stack unreachable (exit 2).
- [ ] 4.3 Build the SPA approval page at `/devices/approve` (label +
  key fingerprint, approve/deny, redirect through login when unauthenticated)
  — verify: web tests cover the unauthenticated redirect, approve binds
  and shows the grant, and deny leaves no grant; page follows
  `web/src` conventions (react-conventions skill).

## 5. CLI: `offtake dev up` proxy agent

- [ ] 5.1 Implement the AF_UNIX HTTP listener (socket dir 0700, socket
  0600, no TCP listener) forwarding requests to `--upstream`
  (`OFFTAKE_UPSTREAM`, default `http://localhost:8080`) with signed
  headers copied through — verify: unit tests assert socket permissions,
  header pass-through, upstream error mapping onto the JSON envelope, and
  that only same-UID connections succeed.
- [ ] 5.2 Add `dev up` (and `dev login`) parser wiring and Ctrl-C clean
  shutdown removing the socket — verify: CLI tests show `dev up --help`
  renders, the socket disappears on shutdown, and no process outlives the
  command.

## 6. Endpoint resolution across existing subcommands

- [ ] 6.1 Implement `resolve_endpoint` (flag > `OFFTAKE_ENDPOINT` >
  live-proxy probe > none, plus `OFFTAKE_PROXY_SOCKET` override) called
  from `main()` before dispatch — verify: unit tests cover all four
  tiers, env-beats-proxy, flag-beats-env, and that `None` leaves every
  existing subcommand's behavior and exit code byte-identical to today.
- [ ] 6.2 Document the precedence and the proxy workflow in a new
  `docs/dev-proxy.md`, linked from `docs/install.md` — verify: the
  documented commands run as written against the compose stack.

## 7. `offtake doctor`

- [ ] 7.1 Implement the check framework (pure check functions returning
  name/ok/detail/category; aggregate exit mapping 0 → 2 → 1 using the
  existing exit constants; report all failures, no fail-fast) — verify:
  unit tests cover the exit-code precedence (config beats runtime, all
  checks still reported) including "no endpoint resolved → exit 2".
- [ ] 7.2 Implement the six checks (dbt present; `dbt --version --output
  json` == stack pin from `/api/version`; profiles render with
  `OFFTAKE_CI_SCHEMA`; `parse_job_spec` on `offtake.jobs.yml`; grant
  valid; artifact store reachable via `head_bucket` or local-dir
  writability) plus `doctor` parser wiring — verify: unit tests cover
  each check's pass and fail path with named failing output, including
  dbt missing (exit 2), version mismatch (exit 2), and endpoint 500
  (exit 1).
- [ ] 7.3 Document `doctor` (what each check means and how to fix it) in
  `docs/dev-proxy.md` — verify: the documented output matches a run
  against the compose stack.

## 8. Integration

- [ ] 8.1 End-to-end test: `dev login` against the stack → `dev up` →
  a proxied authenticated API call succeeds → admin revokes the grant →
  next call relays 401 with the re-login instruction and exit 2 →
  re-login restores access — verify: the automated test passes.
- [ ] 8.2 Update `docs/ui.md` (approval page) and `docs/install.md`
  (version pin env, proxy prerequisites) — verify: links resolve and
  examples run as written; run the repository gate command once for the
  full suite.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied, and verify the archived result.