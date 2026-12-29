# Design

## Context

Applies are rendered as a three-task chain (`fetch prod state → build →
publish prod manifest`) with every task on the single-slot
`offtake_prod_apply` pool and absolute priority weights (`publish > build
> fetch`), which is what makes serialization and last-writer-wins hold
(`src/offtake/orchestrators/airflow.py`). Runs are created two ways:
`POST /api/jobs/{name}/run` (and rerun) through `AirflowAdapter.trigger`,
and the Airflow scheduler for cron'd jobs. The control plane
(`src/offtake/webapi.py`) is a stateless stdlib HTTP server that proxies
Airflow's REST API; its artifacts mount (`/workspace/artifacts`) is
currently **read-only** in compose. Job specs reject unknown keys and are
frozen at `version: 1`. See proposal.md for motivation; the requirements
live in the `prod-apply` and `app-shell` deltas.

Constraints that shaped this design:

- The gate must cover **every** apply trigger path — the scheduler never
  passes through the web API, so an API-only gate is incomplete.
- Approval state must be durable, readable by both the control plane and
  an Airflow task, and uniform for manual and scheduled runs.
- Pool mechanics, priority weights, and the success-only publish task
  must not change.

## Goals / Non-Goals

**Goals:**

- One enforcement point that covers API, rerun, and scheduler-created
  apply runs without touching pool/queue semantics.
- Approval state persisted per run, exposed only through the approval
  API (the contract); internal storage stays a pluggable facet.
- Decisions atomically single-writer, audited, admin-only, and
  separation-of-duties aware, reusing the `add-rbac` / `add-audit-log`
  seams rather than redefining them.

**Non-Goals:**

- Auto-expiry, sweepers, or escalation for abandoned requests (v1
  explicitly does not expire; revisit later).
- Notification fan-out on pending/decided (integration point only, owned
  by `add-notification-settings`).
- CI-side gates; job editing; detailed approval UI polish (screen-level
  only here).
- Multi-replica control-plane HA (single `ui-api` process assumed).

## Decisions

### D1: Enforce the gate inside the DAG as a sensor task, not in the API

Every apply job renders one extra task — `await_approval`, upstream of
`fetch_prod_state`, **off the apply pool** — and the prod-write chain
simply cannot start until it passes. The task is a sensor in
`mode="reschedule"` with a ~60 s poke interval: each poke reads the
approval record and ends, so no worker slot or pool slot is held while a
request waits indefinitely (v1 has no expiry).

- *Alternative: defer `AirflowAdapter.trigger()` until approve.* Rejected
  because scheduler-created runs never traverse the API — the gate would
  only cover manual triggers — and because it would fork the run
  lifecycle into two stores with no shared "run" until approval.
- *Alternative: pause/unpause dag runs.* Per-run pausing still needs a
  watcher for scheduled runs, doesn't carry requester identity, and
  leaves runs visible as paused rather than pending-approval.

Rejection is signaled from the sensor with `AirflowFailException`, which
fails the task immediately without retries; transient record-read errors
raise normally and inherit default retries. The existing `all_done`
snapshot task then records the run as failed (its
`failed_chain_tasks` check already covers any failed non-snapshot task),
prod's manifest is untouched, and later applies are unaffected —
publish stays `all_success` off the build.

### D2: Approval state lives in a per-run record under the shared artifacts mount

Records are JSON files at `<artifacts-mount>/approvals/<run_id>.json`
holding exactly the API's fields (`run_id`, `job`, `status`, `requester`,
`requested_at`, `approver`, `decided_at`, `reason`), written atomically
(temp file + `os.replace`). The record **is** the API payload — no
mapping layer.

- The mount is the already-shared channel between `ui-api` and the
  Airflow container (run snapshots flow over it today), independent of
  the `s3://` artifacts root — approval records are control-plane state,
  not dbt artifacts, so they belong on the local mount like snapshots.
- Compose flips `ui-api`'s artifacts mount from `:ro` to read-write; the
  server writes only under `approvals/` (run-id path segments are
  sanitized exactly like `find_run_snapshot` does). Trade-off: the
  read-only posture was deliberate but advisory — the same container
  already triggers runs.

Creation paths:

- **API/rerun trigger of a gated apply**: the web API allocates the run
  id (same `<job>__<timestamp>` format), persists the record with the
  authenticated principal as requester, *then* triggers the DAG run with
  that id (small extension to `AirflowAdapter.trigger`), so a record
  never goes missing for a run it created. Response becomes
  `{"run_id": ..., "approval": "pending"}`.
- **Scheduled run**: the sensor's first poke creates the record
  if absent, with requester set to the `scheduler` sentinel (a known
  non-user requester, which is why any admin may approve it).

Decisions are written only by `ui-api`, guarded by an in-process lock
around read-check-write, giving exactly-once decisions for the single
control-plane process; the API cross-checks the run's orchestrator state
on approve (`run_not_awaiting` for terminal runs) and filters the list
against runs that still exist.

- *Alternative: store state in the dag run's `conf`.* Rejected: the
  pinned Airflow 2.10.5 stable API `PATCH /dags/{id}/dagRuns/{id}` is
  `update_dag_run_state` (state only — conf is not writable after
  creation), and the list endpoint the proxy uses does not return conf.
- *Alternative: gate task polls the web API over HTTP.* Rejected: adds a
  new network + authentication dependency (machine credentials) between
  Airflow and `ui-api`, and still needs a durable shared volume, so it
  is strictly more machinery than shared files.

### D3: One chip overlay in `webapi`, mirrors D5's single-mapping rule

`run_payload` keeps `state` as the orchestrator's honest report and adds
`approval` (the record's status or null); the display chip resolves as:
record `rejected` → **Cancelled**; record `pending` and run in
queued/running → **Pending approval**; otherwise the existing
`chip_for_state` mapping. This keeps orchestration's
queued/running/success/failed vocabulary untouched (it describes the
orchestrator) while extending the UI vocabulary via the `app-shell`
delta. The same overlay flows through the jobs list "last run" column
for free because both read `run_payload`.

### D4: `approval_exempt` joins the version-1 schema as a validated optional key

`jobspec.py` gains `approval_exempt: bool = False` on `Job`, included in
the allowed-key set and the boolean-type check loop, plus a cross-rule
mirroring the existing `target`/`apply` pair: set on a non-apply job →
`JobSpecError` naming the job (exit code 2 / validation failure).
Rationale for a field rather than "all applies gated, no bypass":
scheduled prod applies (a legitimate trusted-cron pattern) would
otherwise be permanently un-runnable without a human, and strict
unknown-key rejection guarantees the field cannot be silently ignored —
old builds reject the spec loudly instead of running ungated applies,
while pre-change specs validate unchanged (default = gated).

### D5: Consume `add-rbac` and `add-audit-log` through their seams

The decision routes call the identity seam `add-rbac` introduces in
`webapi` (resolve the principal and its roles fresh per request; require
`admin` → 403 `forbidden`; principal identity → `requester`/`approver`
fields; equal known identities → 403 `separation_of_duties`). Approve
and reject emit one audit event each (`actor`, `action`, `run_id`, `job`,
`reason`, `timestamp`) through the hook `add-audit-log` owns. This
change defines neither roles nor audit storage; if those land after this
work, the routes sit behind the same seams and ship last.

### D6: Reject body and route shape

`_route` gains three patterns beside the existing ones
(`GET /api/apply-requests[?status=...]`, `POST
/api/apply-requests/{run_id}/approve|reject`). `do_POST` learns to read
the (optional) JSON body; `reason` is an optional string on reject.
Routing stays a pure function so the in-process route tests keep working.

### D7: Approvals screen (screen-level)

One route `/approvals` under Orchestration → Approvals: a dense
`GET /api/apply-requests` table (job, run id, requester, requested-at)
with per-row Approve and Reject (optional reason) actions, optimistic
removal from the pending list on 200, and the standard empty/error
states. Follows `react-conventions`; visual polish and run-detail
approval affordances are the follow-up change.

## Risks / Trade-offs

- **Indefinite reschedule churn** (a pending sensor re-queues every
  poke) → one lightweight task-instance row per interval; ~60 s default
  keeps it small, and rejecting the request is the documented way to
  close an abandoned run. No expiry is a deliberate v1 contract.
- **`ui-api` mount becomes writable** → write path confined to
  `approvals/` with sanitized run-id segments; the container already
  holds trigger rights, so this is not a new trust boundary, only a
  posture change to note in `docs/ui.md`.
- **Double-decision race** → in-process lock + atomic rename; a
  multi-replica `ui-api` would need CAS — explicitly a Non-Goal until
  the deployment story (add-k8s-deployment) requires it.
- **Trigger-then-record crash window** → eliminated for the API path by
  allocating the run id and writing the record before triggering; a
  scheduled run whose sensor dies before its first successful poke shows
  only as a normal failed run (no record → no overlay).
- **Gate failure leaves a pending record on a terminal run** → approve
  returns 409 `run_not_awaiting`; reject closes the record; run history
  shows the failure honestly (Error), not as pending.
- **Dependency ordering** (`add-rbac`, `add-login`, `add-audit-log` in
  flight) → every integration point is a named seam (D5); tasks mark
  those steps as hand-offs so implementation can sequence around them.
- **Chip overlay requires joining records to runs on every run list** →
  records exist only for apply runs (a handful); one directory read per
  list call, no Airflow round-trips beyond the existing `list_runs`.

## Migration Plan

1. Land spec/validation first (`approval_exempt` + docs) — inert: default
   gates nothing until the DAG re-renders with the sensor.
2. Land the sensor + record plumbing + API routes + compose mount
   change; at the next Airflow re-parse, apply DAGs gain the gate.
   Already-running runs keep their rendered chain (Airflow snapshots the
   DAG at scheduling), so an upgrade never strands an in-flight apply.
3. Land the UI (chip vocabulary, Approvals screen, nav).

Rollback: reject or decide all pending requests first (a pending sensor
rendered into a running DAG must not be removed underneath it), revert
the code, and re-parse; records under `approvals/` are additive data and
can be deleted wholesale — no other state is touched.

## Open Questions

None — expiry policy, notification fan-out, and approval UI detail are
deferred by contract, not unresolved.
