# Proposal

## Why

The new direction's governance pillar needs an answer to "who did what, when,
and what happened" — today nothing records logins, credential issuance, run
triggers, apply approvals, or settings changes, so an operator (or auditor)
has no trail at all, and every in-flight governance change (`add-login`,
`add-rbac`, `add-machine-credentials`, `add-prod-apply-approval`,
`add-ci-event-ingress`) would otherwise invent its own logging. A single
append-only, tamper-evident audit trail with one emission contract gives all
of them — and future features — one place to hook into.

## What Changes

- **New `audit` capability**: a versioned JSON audit-event schema committed
  as a JSON Schema file (external-wire boundary per the encoding policy) —
  `{v, id, ts, actor {identity, type}, action, target, outcome, detail}` —
  plus the emission API (`offtake.audit.emit`) every owning change calls.
- **Event catalog** covering at minimum: login success/failure, device
  grant/revoke, credential issue/revoke, run triggered/rerun (with actor),
  apply approve/reject, environment/notification settings changes, and
  CI event-ingress received — each pinned to its owning change by name.
- **Append-only server-side persistence**: a local SQLite store written
  through the Python standard library (`sqlite3`, INSERT-only, no update or
  per-event delete paths), with a simple sha256 hash chain and a
  `offtake audit verify` CLI check for tamper evidence.
- **Admin-only query API**: `GET /api/audit` with `actor`, `action`, `since`
  filters, cursor pagination, and stable newest-first ordering, using the
  existing uniform error envelope (admin role comes from `add-rbac`).
- **Configurable retention** (`OFFTAKE_AUDIT_RETENTION_DAYS`, default: keep
  events indefinitely), applied only as age-based pruning — no API or command
  deletes an individual event.
- Compose wiring: a writable `./volumes/audit` mount for `ui-api` (the
  artifacts mount is read-only, so the audit store cannot live there).

**Out of scope** (future triggers noted, not built): audit UI screen
(follow-up), SIEM/webhook export, real-time alerting on audit events,
forensic reporting.

## Capabilities

### New Capabilities

- `audit`: the audit event contract (versioned schema + event catalog),
  append-only tamper-evident persistence, the admin query API with filters
  and pagination, and retention rules.

### Modified Capabilities

- none — no existing spec's requirements change; owning changes consume the
  emission contract this capability defines.

## Impact

- **New code**: `src/offtake/audit.py` (emit + store + verification),
  committed JSON Schema under `src/offtake/schemas/`, tests under `tests/`.
- **Touched**: `src/offtake/webapi.py` (route `GET /api/audit`), 
  `src/offtake/cli.py` (`offtake audit verify`, honoring the 0/1/2 exit-code
  contract), `docker-compose.yml` (audit volume + env).
- **Dependencies (emission contract consumers, by name)**: `add-login`
  (auth.login), `add-machine-credentials` (credential issue/revoke/rotate),
  `add-dev-proxy` (device grant/revoke),
  `add-ci-event-ingress` (event.receive — its proposal already declares the
  emission hook), `add-prod-apply-approval` (apply.approve/reject),
  `add-rbac` (admin role for the query API), `add-environment-settings` /
  `add-notification-settings` (settings.update; both screens are read-only
  today — the catalog entry and hook land with this change so their first
  mutation emits immediately).
- **Contracts**: new pinned surface (event schema `v: 1`, API response
  shape, verify exit codes); job spec `version: 1`, CLI exit codes, D7
  layout untouched. No new runtime dependency of its own (`sqlite3`,
  `hashlib` are stdlib); schema validation uses the `jsonschema`
  validator that `add-ci-event-ingress` introduces as its runtime
  dependency (one named hand-off, added here if that change lands second).