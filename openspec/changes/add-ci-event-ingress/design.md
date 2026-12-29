# Design

## Context

- `src/offtake/webapi.py` is a socket-free router: `ApiHandler` formats
  responses but **never reads the request body or headers**, and
  `route_request(method, target, ...)` returns `(status, json)` with a single
  uniform error envelope (`{"error": {"code", "message"}}` via `ApiError` /
  `_error`). Adding `POST /api/events` is the first body-bearing endpoint.
- `offtake ci cleanup --pr <n>` (cli.py) exists and is idempotent
  ("drop schema if exists"), with the exit-code contract 0/1/2. It shells
  out to `dbt run-operation offtake_drop_ci_schema`, so it needs the project
  dir (with the macro), dbt on PATH, and warehouse reachability.
- Compose's `ui-api` service reuses the runner image (dbt present) but today
  mounts the project `:ro`, the artifact store `:ro`, and has neither the
  warehouse mount nor `OFFTAKE_ARTIFACTS_ROOT`/`OFFTAKE_DUCKDB_PATH` — it
  cannot run dbt or write event state as configured.
- `src/offtake/artifacts.py` gives the dual local/s3 store
  (`OFFTAKE_ARTIFACTS_ROOT`, `<root>/<project>/<env>/` layout, boto3 +
  `AWS_ENDPOINT_URL`) — the natural durable home for event records.
- No committed JSON Schema exists yet; the encoding policy requires one for
  this external-wire boundary. `pyproject.toml` has no schema validator.
- Motivation and scope: `proposal.md`; behavior contract:
  `specs/ci/events/spec.md`. docs/ci.md's "Cleanup on merge/close" section is
  only cross-referenced here — rewriting its workaround list into the
  capability matrix belongs to `add-ci-runner-topology`.

## Goals / Non-Goals

**Goals:**

- One stable, CI-agnostic, signed contract (`POST /api/events`) that any CI
  system can call with nothing but the shared secret.
- Deterministic processing: authenticated → validated → deduplicated →
  dispatched → recorded → emitted, with every failure expressible in the
  existing error envelope.
- Event records durable in the store the stack already runs (local path or
  s3), replay-safe by event id, ready for audit ingestion.
- Compose/deployment shape that lets the API container actually run cleanup.

**Non-Goals:**

- Per-vendor server-side configuration of any kind (explicit anti-goal): no
  adapter registry, no sender matching, no vendor allowlist.
- Token issuance, scopes, or identity→roles resolution
  (`add-machine-credentials`, `add-rbac`); human sessions (`add-login`).
- Audit persistence or an event query API (`add-audit-log` owns storage; no
  `GET /api/events` this change).
- Event types beyond `pr.opened` / `pr.pushed` / `pr.closed`.
- The capability matrix ("what can this CI system do?"), the nightly-sweep
  fallback, and the wrapper checklist — re-homed to
  `add-ci-runner-topology`'s `ci/runner-topology` capability; this change
  only cross-references them.
- Offline/air-gap behavior; everything runs inside the stack's own network.

## Decisions

### D1 — Body/headers plumbing: extend the pure router, not the socket layer

`ApiHandler._dispatch` reads the body once (`Content-Length` bounded) and
forwards it plus the two ingress headers to `route_request`, which gains
optional `body: bytes = b""` and `headers: Mapping[str, str]` parameters and
passes them only to the events route. Rationale: keeps `route_request`
socket-free, so the existing test style (direct `route_request(...)` calls in
`tests/test_webapi*.py`) exercises signature/timestamp logic without HTTP.
Alternative: handle events entirely inside `ApiHandler` — rejected: splits
routing/error-envelope handling into two places and pushes logic above the
testable seam.

### D2 — Envelope contract: committed schema + `jsonschema`

The envelope is validated against `src/offtake/schemas/event-envelope-v1.json`
(package data, shipped in the wheel; loaded via `importlib.resources`), using
a new pinned runtime dependency `jsonschema`. The schema requires
`v` (integer), `type` (string), `id` (non-empty string), `occurred_at`
(RFC 3339 string), `payload` (object with `pr` integer ≥1, `branch`,
`commit`, `project` strings) and — via an `if/then` on
`type == "pr.closed"` — `payload.merged` boolean. The schema allows any
integer `v ≥ 1`; the version rule is enforced in code so an unsupported
version yields the distinct `unsupported_version` error naming the supported
major (currently 1), while unrecognized extra fields inside a supported
version pass through (forward-compat). Alternative: hand-rolled validation —
rejected: the committed schema *is* the contract, and a second validator
drifts from it.

### D3 — Signature scheme: `X-Offtake-Timestamp` + `X-Offtake-Signature`

`X-Offtake-Timestamp: <unix seconds>`,
`X-Offtake-Signature: sha256=<hex hmac-sha256 of f"{timestamp}.{raw_body}">`,
secret from `OFFTAKE_EVENTS_SECRET` (single per-deployment value; compose
plumbs `${OFFTAKE_EVENTS_SECRET:-}` into `ui-api`). Verification happens
before parsing, with `hmac.compare_digest`, and the timestamp must be within
±300 s of server time. Unset secret ⇒ every delivery fails closed with
`events_disabled`. Replays inside the window are stopped by event-id
deduplication, not a nonce cache (ids are the replay contract). Alternatives:
per-sender secrets (rejected — vendor knowledge server-side, anti-goal);
bearer/JWT tokens (rejected — no claims-bearing tokens anywhere in the
contract policy, and scope mechanics belong to `add-machine-credentials`).

### D4 — Processing order (also the spec's rejection taxonomy)

1. method → `method_not_allowed` (405)
2. `Content-Type` → `unsupported_media_type` (415)
3. signature/timestamp → `invalid_signature` / `stale_timestamp` (401), or
   `events_disabled` (503) when no secret is configured
4. schema → `invalid_envelope` (400)
5. version → `unsupported_version` (400); type → `unknown_event_type` (400)
6. dedupe on `id` → replay stored response with `duplicate: true`, no
   side effects
7. dispatch (`pr.closed` + `merged` only) → non-zero exit ⇒
   `action_failed` (500), id **not** consumed
8. record event + outcome to the store → write failure ⇒
   `event_store_unavailable` (500), id not consumed, no action re-run needed
   (cleanup is idempotent)
9. emit to the audit sink, then 200 `{"event_id", "duplicate": false,
   "action": {...}?}`

Authenticating before parsing means even malformed bodies never reach
unauthenticated error paths; "id consumed only on record" is what makes
failed deliveries safely retryable while successful ones replay verbatim.

### D5 — Idempotency + persistence: one file per event in the artifact store

Layout `<artifacts-root>/_events/<project>/<event-id>.json` (full envelope +
`recorded_at` + action outcome), written through the same helpers/pattern as
`artifacts.py` (local dir and s3 both supported; `_events` is a reserved
underscore segment, unreachable as a dbt project name after
`sanitize_identifier`). Dedupe = existence check (`Path.exists()` /
`head_object`), so no separate index to keep consistent. The record is
written **after** a successful dispatch (success path only), which is what
"replay returns the stored outcome" and "failures retry" both follow from.
Race: two concurrent deliveries of one id can both pass the existence check;
both dispatches are idempotent and last-write-wins yields one record —
accepted. Alternatives: a JSONL log (rejected: append isn't atomic across
local/s3, needs a second index); an app database (rejected: the stack has no
app DB — Postgres exists only for Airflow).

### D6 — Cleanup dispatch: synchronous subprocess of the existing CLI

Run
`[sys.executable, "-m", "offtake.cli", "ci", "cleanup", "--project",
<OFFTAKE_PROJECT_DIR>, "--pr", <n>]` in-process to the API container,
capture the exit code, and surface it in `action.exit_code`. Rationale:
reuses the documented 0/1/2 contract verbatim (no second implementation of
"drop the schema"), and the runner image already ships dbt. Synchronous
because one `run-operation` is seconds and the caller is CI, not a user
session — a 202+poll design would require a status endpoint that is out of
scope. Execution *location* stays a pluggable facet of the contract
(warehouse reachability): this chooses the API container, which requires the
compose changes below; delegating later (e.g. through the orchestrator)
would not change the endpoint's observable behavior.

Compose changes for `ui-api`: project mount `:rw` (dbt writes `logs/`,
`target/`), add the warehouse mount + `OFFTAKE_DUCKDB_PATH`, add
`OFFTAKE_ARTIFACTS_ROOT` + `AWS_ENDPOINT_URL`/credentials (event store over
s3, same as the rest of the stack), make the artifacts mount writable or
point it at s3, and pass `OFFTAKE_EVENTS_SECRET`.

### D7 — Audit emission hook

After a successful record the handler calls a registered in-process sink
(`set_audit_sink(callable)`-style registration; default `None`) with the
recorded event dict. Sink exceptions are logged and never propagate into the
response (the spec pins that a missing sink changes nothing; a failing sink
likewise must not fail an already-recorded delivery). `add-audit-log` will
register the sink and own persistence format/lifetime. Alternative: writing
audit rows directly here — rejected: duplicate ownership of the audit trail.

### D8 — Docs: sender contract here, wiring matrix re-homed

Docs work in this change is limited to the sender-facing contract (envelope
fields, `X-Offtake-Timestamp` / `X-Offtake-Signature` headers, the
`"<ts>.<body>"` signature recipe, ±300 s window, `OFFTAKE_EVENTS_SECRET`,
and an illustrative signing snippet) plus a cross-reference added to
docs/ci.md's "Cleanup on merge/close" pointing at `POST /api/events`. The
capability matrix (*can this CI POST/signed on close?* → automatic cleanup;
*cannot* → nightly sweep), the sweep recipe itself, the rewrite that removes
the three-workaround list, and the conforming-wrapper checklist all belong to
`add-ci-runner-topology`'s `ci/runner-topology` capability — referenced by
name from our docs, never authored here, so the two changes never edit the
same guidance block. Alternative: keeping the matrix here — rejected: the
addendum re-homes every "what the CI can do" concern to runner topology.

## Risks / Trade-offs

- [API container currently cannot run dbt (ro mounts, no warehouse)] →
  D6's compose changes are a hard prerequisite; tasks gate the endpoint's
  cleanup scenario on them.
- [Sync cleanup lengthens the webhook request (seconds)] → acceptable for
  CI callers; the response *is* the outcome, no polling needed. If it ever
  grows, D6's location facet allows delegation without spec changes.
- [Clock skew vs the 300 s window] → window matches common webhook
  practice; senders get a distinct `stale_timestamp` code to retry with a
  fresh timestamp; NTP is assumed inside the own-network deployment.
- [Secret in env var (rotation = redeploy)] → acceptable at this stage;
  issuance/rotation mechanics are explicitly `add-machine-credentials`'
  seam; the endpoint only reads whatever secret it is given.
- [Dedupe race on concurrent duplicate deliveries] → bounded by idempotent
  cleanup + last-write-wins single record (D5).
- [New runtime dependency (`jsonschema`)] → small, ubiquitous, pinned in
  pyproject; the alternative (hand-rolled) risks contract drift (D2).

## Migration Plan

Purely additive: no existing endpoint or CLI behavior changes. Deploy =
set `OFFTAKE_EVENTS_SECRET`, apply the compose changes, restart `ui-api`.
Rollback = unset the secret: the endpoint fails closed (`events_disabled`)
and everything else behaves as today.

## Open Questions

- Exact registration API name/shape for the audit sink — deferred to
  `add-audit-log` (it registers; this change only defines the call point and
  its no-fail semantics). Does not affect the spec, approach, or tasks.