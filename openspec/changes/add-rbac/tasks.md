# Tasks

## 1. Role store and bootstrap

- [ ] 1.1 Implement the role store: load `OFFTAKE_ROLES_FILE` (default
  `.offtake/roles.json`) into a lock-guarded in-memory dict, write through on
  every mutation, treat an unreadable/absent file as an empty store (design
  D3). Verify: `uv run pytest tests/test_rbac_store.py -q` — assignments
  round-trip across reload, corrupted file → empty (fail closed), concurrent
  read/write does not raise.
- [ ] 1.2 Implement bootstrap seeding: on startup, record subjects from
  `OFFTAKE_BOOTSTRAP_ADMINS` as `admin` only when the loaded store is empty;
  a non-empty store ignores the variable (design D4). Verify:
  `uv run pytest tests/test_rbac_store.py -q` — fresh store seeds admins,
  non-empty store stays untouched across a simulated restart (revocation
  sticks).

## 2. Authorization middleware (ui-api)

- [ ] 2.1 Add the permission classification table and the authorization
  guard in `route_request`, right after the add-login auth guard: static
  method+path → permission, unlisted routes → admin (fail-closed default),
  exempt `GET /api/health` and `/api/auth/*`, denial → 403 envelope
  `{"error": {"code": "forbidden", ...}}` with no side effect (design D1/D2).
  Verify: `uv run pytest tests/test_webapi_rbac.py -q` — viewer read OK /
  trigger 403, developer trigger OK / admin route 403, unauthenticated still
  401 before any 403, empty store → 403 while health and session keep
  working.
- [ ] 2.2 Add a route-coverage test that walks every path branch in
  `_route` and asserts each classifies to a declared permission (design
  D2 risk). Verify: `uv run pytest tests/test_webapi_rbac.py -q` passes, and
  the test fails when a new branch is left unclassified.
- [ ] 2.3 Add the apply refinement: `POST /api/jobs/{name}/run` for an
  `apply: true` job and rerun of an apply run require `prod-apply` (admin),
  rejecting `developer` with the 403 envelope before any orchestrator call
  (design D2). Verify: `uv run pytest tests/test_webapi_rbac.py -q` —
  developer triggering an apply job and rerunning an apply run both get 403
  with no run queued; admin succeeds.
- [ ] 2.4 Extend `GET /api/auth/session` with a fresh `roles` field read
  through the store accessor (design D8, hand-off to add-login's endpoint).
  Verify: `uv run pytest tests/test_webapi_rbac.py -q` — roles appear for
  the session subject and reflect a role change on the next call with the
  same session.
- [ ] 2.5 Document the endpoint permission column in `docs/ui.md` (new
  `Permission` column over the API table) and the mapping/fail-closed rule in
  `docs/authorization.md`. Verify: the tables name every route in the spec's
  mapping, including the health/auth exemptions.

## 3. Machine credential intersection

- [ ] 3.1 Make the guard consume an identity object carrying `subject`, kind
  (human/machine) and scopes; compute effective permissions as
  `permissions(role) ∩ permissions(scopes)` for machines, unknown scope
  values grant nothing, role freshness unchanged (design D5, seam for
  `add-machine-credentials`). Verify:
  `uv run pytest tests/test_webapi_rbac.py -q` with synthetic machine
  identities — admin-role + `read` scope reads OK and is 403 on settings;
  viewer-role + `run-dev` scope is 403 on trigger; no scopes or unknown
  scope → all gated routes 403; revoking the subject's role denies the next
  request.

## 4. Role-management API

- [ ] 4.1 Implement `GET /api/roles`, `PUT /api/roles/{subject}` and
  `DELETE /api/roles/{subject}`: admin-only, 400 `bad_request` on an unknown
  role name, 409 `conflict` when the last admin would be removed, store
  unchanged on every rejection (design D6). Verify:
  `uv run pytest tests/test_webapi_rbac.py -q` — non-admin gets 403, admin
  assign/revoke works and takes effect on the target's next request, invalid
  role and last-admin removal each leave the store unchanged with the
  specified envelope.

## 5. Audit emit hook

- [ ] 5.1 Add `emit_auth_event` with a registered-sink list; emit on every
  403 denial (subject, required permission, route) and every successful role
  mutation (actor, target, old, new) — emission only, no storage (design D7,
  seam for `add-audit-log`). Verify:
  `uv run pytest tests/test_webapi_rbac.py -q` with a captured sink — one
  event per denial and per role mutation, none for allowed requests.

## 6. Configuration

- [ ] 6.1 Wire compose: `OFFTAKE_BOOTSTRAP_ADMINS` defaulting to the
  documented local-dev account subject, `OFFTAKE_ROLES_FILE` pointing at a
  writable path, and a matching `./volumes/state` mount for `ui-api` (the
  project dir stays read-only). Verify: `docker compose config -q` succeeds
  and the rendered `ui-api` block contains the env pair and the mount.

## 7. Integration checks

- [ ] 7.1 Full-suite regression: `uv run pytest -q` passes with the new
  guard active (add-login's auth tests still green under the new 403 layer).
- [ ] 7.2 Fresh-install posture check: empty store + no bootstrap → login
  succeeds, session shows no roles, a gated read returns the 403 envelope;
  bootstrap-seeded admin restores full access (spec "Authorization fails
  closed before roles are configured"). Verify: automated test in
  `tests/test_webapi_rbac.py`, plus a `docker compose up` spot check of the
  dev-login → admin flow.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied
  (only after `add-login` has landed — this change stacks on it).
- Verify the archived result.