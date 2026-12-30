# Design

## Context

`webapi.py` is a stdlib `ThreadingHTTPServer` whose `route_request` is a pure
function returning `(status, payload)`; `add-login` (landing first) wraps
dispatch with an auth guard: 401 envelope on a missing/invalid session,
exempting `GET /api/health` and `/api/auth/*`, and exposes the subject via
`GET /api/auth/session`. There is no role, permission, or scope concept in the
codebase yet. `docker-compose.yml` mounts the project dir into `ui-api`
**read-only**, so any writable server state needs its own mount.
`add-machine-credentials`, `add-prod-apply-approval`, `add-ci-event-ingress`,
and `add-audit-log` are in flight and currently empty — seams to them must be
named here, not invented from their internals. See proposal.md for motivation.

## Goals / Non-Goals

**Goals:**

- One authorization point, inside `route_request`, testable without sockets.
- Fresh per-request resolution: roles live only in server state, never in
  cookies/tokens.
- A fail-closed default for unconfigured deployments and for future endpoints.
- A durable role store that survives restarts, seeded once from an explicit
  bootstrap.

**Non-Goals:** multi-tenancy (never), SSO/identity policy (add-login),
approval workflow mechanics (add-prod-apply-approval), credential issuance
and validation mechanics (add-machine-credentials), audit persistence
(add-audit-log), any UI (role management and permission-aware affordances are
future changes), permission checks in the CLI (the CLI contract is unchanged;
CI authenticates as its own machine credential only where ui-api is called).

## Decisions

**D1 — Middleware order: 401 guard, then 403 guard, then dispatch.**
`route_request` runs the add-login auth guard first (identity established or
401), then an authorization guard that resolves the identity → effective
permissions and compares against the permission the route demands, then
dispatches to `_route`. *Why:* keeps 401/403 strictly ordered and keeps a
single testable function as the enforcement point (same pattern the auth
guard established — one convention, not two).

**D2 — Two-stage route classification: coarse shape check in the guard, one
refinement in the apply branch.** The guard classifies `(method, path)` from
a static table (`read` routes are GETs of the listed resources; `run-dev` is
`POST /api/jobs/*/run`, `POST /api/runs/*/rerun`, `POST /api/develop/*`;
`roles` is `/api/roles…`; anything unlisted → `prod-apply`-equivalent admin
check, the fail-closed default). One case cannot be classified statically:
whether a triggered job is an apply job. The guard admits it under `run-dev`,
and `_trigger_job` refines: if the loaded job spec declares `apply: true`,
the caller must hold `prod-apply` (admin) or it returns the 403 envelope.
*Alternative:* classify after loading the spec in the guard — rejected: it
duplicates a parse per request for every route. The refinement keeps the
existing single spec load.

**D3 — The role store is a small JSON file, write-through behind a lock.**
`OFFTAKE_ROLES_FILE` (default `.offtake/roles.json` under the cwd; compose
sets it to a writable path and adds the matching mount) holds
`{"subject": "viewer"|"developer"|"admin"}`. The process keeps an in-memory
dict behind a `threading.Lock` as the authoritative copy — reads are
lock-guarded dict lookups on every request (fresh by construction); every API
mutation updates the dict and rewrites the file, so assignments survive
restart. *Alternative:* env-only roles (`OFFTAKE_ROLES=dev:admin,…`) —
rejected: assignments made through the admin API would silently revert on
every restart, which contradicts the governance goal. Hand-edited files are
picked up on restart (documented); no file-watching — one writer, one
process.

**D4 — Bootstrap: `OFFTAKE_BOOTSTRAP_ADMINS`, seed only into an empty
store.** At startup, if the store loaded empty, the comma-separated subjects
are recorded as `admin`; otherwise the variable confers nothing. *Why this
over "first login becomes admin":* `add-login` accounts are pre-provisioned
deploy-time config, so there is no account-creation event to hang "first
claims it" on; with OIDC, "whoever signs in first" could be an unintended
party at the provider; and an env var is deterministic, restart-safe, and
reviewable next to the other compose defaults. *Why seed-once:* a revoked
admin must not reappear on restart. Lockout recovery (store non-empty with no
admin) = edit the file or clear it and restart with bootstrap — documented,
and prevented day-to-day by the last-admin guard (D6).

**D5 — Scopes are the permission vocabulary.** Machine credentials carry a
scope list drawn from the very permission names this change defines
(`read`, `run-dev`, `prod-apply`, `credentials`, `settings`,
`event-ingress`, `roles`); effective permissions = `permissions(role) ∩
permissions(scopes)`. Unknown scope values grant nothing (fail closed).
*Seam:* `add-machine-credentials` owns issuance/validation and takes scope
values from this vocabulary — its proposal already defers the role definition
to this change, so the intersection is computed here, once, in the same guard.

**D6 — Guard rails on the role API.** `GET /api/roles` →
`{"roles": [{"subject", "role"}]}`; `PUT /api/roles/{subject}` with
`{"role": ...}`; `DELETE /api/roles/{subject}`. Unknown role → 400
`bad_request`; an operation leaving zero admins → 409 `conflict`, store
unchanged; permission failures → 403 `forbidden`. All mutations are admin-only
and emit audit events (D7). The uniform envelope makes the new codes fit the
existing `{"error": {"code", "message"}}` contract with no serialization
change.

**D7 — Audit = an in-process emit function, no storage.**
`emit_auth_event(kind, **fields)` calls registered sinks and logs; this change
registers no sink beyond the logger, `add-audit-log` registers the persistent
one. Emitted for every 403 denial (subject, required permission, route) and
every successful role mutation (actor, target, old, new). Deliberately
minimal so the two changes never share more than the event seam.

**D8 — `GET /api/auth/session` gains a `roles` field.** The add-login handler
reads the store through the same accessor as the guard (fresh per call) and
returns `{"subject", "method", "roles": [...]}`. Additive field — no change
to add-login's stated requirement, just an extension of its payload.

## Risks / Trade-offs

- [Classification table drifts from `_route`] → one test asserts every route
  reachable in `_route` classifies to a declared permission (fail-closed
  default makes drift a 403 for non-admins, not a hole, but the test keeps
  viewer/developer UX honest).
- [Apply-refinement miss lets a developer trigger prod] → the refinement
  lives in `_trigger_job`, the only path to start a job; reruns of apply runs
  go through the same check; test covers trigger + rerun of an apply job as
  `developer` → 403.
- [Roles file lost or corrupt] → fail closed: unreadable store = empty store
  = everything gated (and bootstrap may re-seed); logged at startup.
- [Single-process assumption] → same as sessions (add-login D2): one
  `ui-api` process; a second replica would need shared state — out of scope,
  consistent with the rest of the stack.
- [403s surprise the SPA] → API-level delta by design; `app-shell`'s "no
  screen fails silently" already surfaces envelope messages; permission-aware
  UI is a future change.

## Migration Plan

Lands after `add-login` (it owns 401 and the subject seam). Deployments
upgrade by setting `OFFTAKE_BOOTSTRAP_ADMINS` to their operator subject
(compose default maps it to the documented local-dev account, preserving the
5-minute acceptance: dev login → admin → everything works). Un-upgraded
operators with roles unconfigured get 403s with an explicit message — the
intended BREAKING, called out in the proposal. Rollback = revert the change
and the env var; no data format exists outside the roles file.

## Open Questions

None.