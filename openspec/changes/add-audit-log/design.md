# Design

## Context

`webapi.py` is a stdlib `ThreadingHTTPServer` whose `route_request` is a
pure, in-process-testable function returning `(status, payload)` with the
uniform `{"error": {"code", "message"}}` envelope; there is no persistence
layer anywhere in the control plane (Airflow owns its own metadata DB, the
artifact store owns dbt artifacts). The `ui-api` compose service mounts
`./volumes/artifacts` **read-only** and the artifact root may be an
`s3://` prefix. `AGENTS.md` pins stdlib-first (runtime deps: PyYAML,
boto3) and the CLI exit-code contract `0/1/2`. In-flight governance
changes already promise an in-process audit seam: `add-rbac` publishes
denials/role changes, `add-prod-apply-approval` publishes decisions,
`add-ci-event-ingress` publishes recorded deliveries (and introduces the
repo's first committed JSON Schema plus the `jsonschema` runtime
validator), `add-login` / `add-machine-credentials` / `add-dev-proxy`
publish auth and credential events. No storage, emission API, or query
surface exists today; `GET /api/audit` 404s and triggers/reruns record no
actor (grounded in `webapi.py` route table).

## Goals / Non-Goals

**Goals:**

- One emission entry point any change can call in-process, whose failures
  never mask a business outcome (repo precedent: `alerts.py`).
- Append-only, locally durable storage with cheap filtered queries —
  zero new services to operate on a single-tenant stack.
- A machine-checkable event contract (committed JSON Schema) shared by
  writers and the query boundary.
- Deterministic tests: no network, no docker, no dbt binary.

**Non-Goals:**

- Audit UI, SIEM/webhook export, alerting on audit events, forensic
  reporting (proposal's OUT list — future triggers).
- Multi-process/multi-host writers or shared remote storage (single
  `ui-api` process today; revisiting needs a different store).
- External anchoring of the hash chain (no notarization/transparency log).
- Rate-limiting or deduplicating high-volume events such as denials.

## Decisions

**D1 — Store: one local SQLite database via stdlib `sqlite3`.**
`OFFTAKE_AUDIT_DB` (default `volumes/audit/offtake-audit.db`, mirroring
`DEFAULT_ARTIFACTS_ROOT`'s relative-path convention), created with its
parent directory on first write. *Alternatives:*
- **JSONL under a D7-consistent path** — rejected: D7 keys are
  `<root>/<project>/<env>/` and the environment inventory treats the
  middle segment as an environment name, so an audit file inside that
  tree would pollute state discovery; the artifact mount in `ui-api` is
  read-only; an `s3://` root has no append primitive (each event would
  rewrite an object); and `?actor=&action=&since=` queries would re-scan
  the whole file per request while retention would rewrite it.
- **Postgres / external DB** — rejected: single-tenant self-hosted
  posture, and `AGENTS.md` excludes Postgres from scope; `sqlite3` is
  stdlib, so stdlib-first is preserved with zero new dependencies.
- The `_events/` underscore-segment precedent from `add-ci-event-ingress`
  does not apply: ingress events are immutable per-delivery objects
  keyed by id, the audit trail is an ordered append stream with queries.

**D2 — Event schema: `src/offtake/schemas/audit-event.v1.json`, closed
shape, catalog as an enum.** Draft 2020-12, `additionalProperties: false`
on `actor` and the top level, `v` `const: 1`, UUID pattern for `id`,
fixed-precision UTC pattern for `ts`, `<kind>:<id>` pattern for `target`,
`detail` an object (default `{}`). The `action` field is an enum holding
exactly the catalog from `specs/audit/spec.md` — the catalog is then
machine-enforced at both the write and read boundaries. Adding an action
is an additive enum edit; only shape changes bump `v` and ship a new
schema file. Validation at emission uses the `jsonschema` package whose
runtime dependency `add-ci-event-ingress` introduces (named hand-off in
the tasks: add the dependency line here if that change lands second —
one line, not two conventions).

**D3 — Emission API: one keyword-only function, never raises.**
`offtake.audit.emit(*, identity, actor_type, action, target, outcome,
detail=None) -> None` — validates against the committed schema
(invalid ⇒ log error, write nothing: a contract bug, caught by tests),
then appends (I/O failure ⇒ log error, continue). Call sites are the
mutation handlers themselves — the existing `_trigger_job`/`_rerun`
routes plus each peer change's new routes — invoked before the response
is built. *Why never-raise:* spec requires audit failure never to mask or
reverse an outcome; an audit outage must not 500 a trigger or a login
(repo precedent: "nothing here may mask a run outcome"). Contract safety
comes from catalog-driven tests, not from raising. A `typing.Protocol`
sink is unnecessary — there is exactly one store and no swappable
implementation (Protocol is for interfaces with multiple consumers of
in-process behavior; a plain function is the boring choice).

**D4 — Table shape, ordering, and timestamps.** One table:
`audit_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE,
ts TEXT, actor_identity TEXT, actor_type TEXT, action TEXT, target TEXT,
outcome TEXT, detail TEXT, prev_hash TEXT, hash TEXT)`. Writes are
INSERT-only under a process-wide lock (one writer process, threaded
server); readers open read-only. `seq` gives the contiguous, strictly
increasing order the spec demands and doubles as the pagination key.
`ts` is normalized at emission to fixed precision
(`YYYY-MM-DDTHH:MM:SS.ffffffZ`, UTC) so lexicographic order equals
chronological order — required for a correct `since` string comparison;
`since` input is normalized the same way before comparison. `detail` is
stored as canonical JSON (`sort_keys`, compact separators) — the same
bytes feed the hash chain.

**D5 — Query handler and pagination.** A `_audit_list` handler in the
existing route table: `WHERE (retention cutoff) AND seq < :cursor AND
actor_identity = :actor AND action = :action AND ts >= :since ORDER BY
seq DESC LIMIT :limit`; `next_cursor` is the last returned `seq`
(opaque string; `null` when the page is short). Keyset pagination on
`seq` is what makes pages stable under concurrent appends — new events
only ever take positions above every cursor. Filter parse failures raise
`ApiError(400, "invalid_query", …)` (a new code, same envelope). The
route is registered into `add-rbac`'s permission map as admin-class; the
401/403 behavior itself belongs to `add-login`/`add-rbac` middleware, not
to this handler. Retention is applied as a read filter *and* by the
background purge (D6), so the spec's "older events absent from queries"
holds immediately rather than after the next purge tick.

**D6 — Retention: read-filter + periodic age sweep.**
`OFFTAKE_AUDIT_RETENTION_DAYS`, unset/`0` = keep indefinitely (default).
A daemon thread purges `WHERE ts < cutoff` at startup and every 24h;
reads also apply the cutoff. Only age predicates ever appear in a
`DELETE` statement — no API, parameter, or CLI path deletes by id/actor/
action (spec's compliance posture).

**D7 — Tamper-evidence: plain sha256 chain, no Merkle tree or signing.**
`hash = sha256(prev_hash + "\n" + canonical_event_json).hexdigest()`,
first row chains from 64 zero hex chars; `prev_hash`/`hash` are stored
columns but deliberately not part of the event JSON, so the wire schema
stays exactly the specified eight fields. `offtake audit verify` walks
`seq` order recomputing each hash and checking contiguity: exit `0`
intact, `1` mismatch/gap (the contract's "check found problems" class),
`2` store missing/unreadable (config/IO). *Why this and not nothing:*
~20 lines of stdlib `hashlib` that detect out-of-band edits, deletions,
and truncation — the assignment's tamper-evidence ask. *Why not a Merkle
tree / signature:* key management and rotation for a single-tenant box
that could equally rewrite the whole chain; no external anchor exists to
make signing meaningful. Known limit (Risk below).

**D8 — Compose wiring.** `ui-api` gains
`OFFTAKE_AUDIT_DB: /workspace/audit/audit.db` and a writable
`./volumes/audit:/workspace/audit` mount (the artifacts mount stays
read-only); `volumes/*` already ignores the directory. The CLI-verify
path shares the same env var, so `docker compose run … offtake audit
verify` checks the same bytes the server writes.

## Risks / Trade-offs

- [A host-level attacker can rewrite the chain (hash chain is not
  externally anchored)] → Accepted for single-tenant self-hosting: the
  chain still catches accidental edits, partial tampering, and
  truncation; a real anchor would be a future, separately scoped
  feature.
- [Audit write loss during disk-full/outage is silent to the caller]
  → By design (never mask an outcome); mitigated by a loud error log per
  failed emission, the dedicated volume, and retention.
- [A peer change lands its emission call before this one exists] → The
  seam name/signature is published in this design; ordering is
  coordinated through the change list, and each peer's catalog test in
  this change fails loudly if the seam moved.
- [`authz.denied` can be high-volume under scanning] → Events are
  append-only and cheap (one indexed insert); rate shaping is a future
  trigger, out of scope here.
- [Enum catalog means adding an action touches the schema file] →
  Intentional: catalog changes are contract changes and should be
  deliberate, additive, and tested.
- [Two changes may both add the `jsonschema` dependency line] → Trivial
  duplicate-line merge; tasks name who adds it conditionally.

## Migration Plan

No migration: the store is created on first write; nothing existing
changes observable behavior except the new route and emissions. Rollback
is inert — stop calling `emit` (or unset the route), leave the file in
place; no reader depends on the store other than the verify command.

## Open Questions

None — storage, seam signature, response shape, error codes, retention
default, and verify exit codes are all pinned by the spec or above.