# Design

## Context

See proposal.md for motivation. Constraints that shape this design:

- Pinned dbt-oss 2.0.15 has **no `dbt apply` subcommand** (verified: `dbt
  --help` lists build/run/test/... only) — apply is a semantics we
  orchestrate: `dbt build --select state:modified+ --defer --state <prod
  manifest>` against the prod target, mirroring dbt Cloud's merge-job
  behavior (docs.getdbt.com/docs/deploy/continuous-deployment).
- DuckDB is file-backed (D5): one writer per file; schemas *within* a file
  share the lock, so per-developer isolation requires per-developer
  **files**, not just namespaces.
- `add-scheduling-alerting` lands first: adapter, render layer
  (`render_dag`/`build_dag`), pools, and artifact layout D7
  (`<root>/<project>/<env>/manifest.json` via `offtake artifacts`).
- The airflow container currently has no object-store credentials
  (deliberate in that change: defer degrades with a warning).

## Goals / Non-Goals

**Goals:**

- Two developers can build concurrently with zero lock contention and zero
  visibility into each other's work; setup is one identity variable.
- Every prod write flows through one serialized, observable, last-writer-
  wins queue whose state comparisons stay correct across successive
  applies.
- Job spec stays `version: 1`; all changes additive except the one
  validation rule, which gets a migration note.

**Non-Goals:**

- PR/CI merge jobs beyond existing `defer` behavior; per-environment
  secret scoping; multi-warehouse targets (D6 unchanged).
- UI for workspace management (the control plane shows apply runs as
  ordinary runs; identity plumbing for UI-triggered dev runs is a UI-change
  follow-up).
- Dev workspace lifecycle/GC (disk growth accepted for MVP).

## Decisions

### D1: Dev identity is one env var; profiles.py renders the workspace

`OFFTAKE_DEV_USER` identifies the developer for a run (unset → the
non-personal `ci` target, never a personal workspace). `profiles.py`
renders the dev target as **schema `dbt_<user>` + path
`<warehouse root>/dev/<user>.duckdb`** (sanitized identifier), prod stays
the shared warehouse file. The renderer is the single chokepoint: if a dev
identity is present it can only ever produce dev paths — the prod path is
structurally unreachable for dev-identified runs (spec: "dev runs can never
write prod").

- **Why env var:** works identically for CLI (`offtake ci build`), the
  runner container (`-e OFFTAKE_DEV_USER=allen`), and later the UI (sets it
  per request); no per-developer file edits to share.
- **Alternative rejected:** per-user entries in `profiles.yml` — N
  duplicates of the target block, forgotten in reviews; the D5 seam exists
  precisely to render targets from config.

### D2: `apply: bool` job field; prod target ⇔ apply job

New optional `Job.apply` (default false, no version bump). Validation
rules added to `parse_job_spec`:

- `target: prod` without `apply: true` → `JobSpecError` naming the job
  (spec scenario).
- `apply: true` with any other target → `JobSpecError` (apply is defined
  as writing prod; symmetric rule keeps the invariant "prod writes happen
  iff apply jobs run").

Migration note in `docs/job-spec.md`: existing specs targeting prod must
add `apply: true`. The sample spec's nightly targets dev (default) and is
unaffected; the sample gains a dedicated apply job as the demo of the
queue.

### D3: Apply render path = state-compare build + prod manifest refresh

The render layer emits, for an apply job:

1. `dbt build --select state:modified+ --defer --state <prod manifest>
   --target prod` (defer resolves unselected nodes against state — same
   mechanism `Job.defer` already uses).
2. On success, a post-step that publishes the resulting
   `target/manifest.json` as the new `<project>/prod/manifest.json` in the
   artifact store (existing `offtake artifacts` machinery).

The manifest refresh is what makes last-writer-wins *true*: the next
queued apply compares against post-apply state (spec scenario "second
apply's state comparison reflects the first apply's completed changes").
Failure path skips step 2 — prod manifest keeps its last-good state, and
the next apply compares against reality (spec: failure doesn't wedge the
queue).

To do this from the airflow container, compose wires the object-store env
into the airflow service (`OFFTAKE_ARTIFACTS_ROOT=s3://offtake-artifacts`,
`AWS_ENDPOINT_URL`, keys) plus `depends_on: rustfs` — reversing the
earlier deliberate omission, now that apply *requires* prod-state
read/write. Bind-mount fallback (D7 supports it) rejected: two different
stores behind one layout would desynchronize CI's view from apply's.

### D4: One pool, one slot — the queue

All tasks of apply jobs run under Airflow pool `offtake_prod_apply` with
**1 slot** (config, via `default_args`/pool param in the render path).
Dev and CI tasks use no pool and stay unbounded (spec: dev builds never
queue behind each other). Airflow queues overflow slot requests in
submission order for identical tasks; combined with D3's manifest refresh,
observed behavior is sequential FIFO.

- **Rejected alternatives:** external lock/queue service (new process,
  violates "Airflow is the queue"); `max_active_runs=1` on a single shared
  apply DAG (fights the one-DAG-per-job model from `add-scheduling-alerting`
  D1 and only works while one apply job exists).
- **Risk:** Airflow's pool scheduling is starvation-avoidance, not a
  contractual FIFO — task 4.3 verifies order empirically with concurrent
  triggers; if flaky, fall back to giving apply tasks a shared priority
  weight so queue order is explicit.

### D5: Job spec and docs touchpoints

- `docs/job-spec.md`: `apply` field row + example + the migration note.
- `docs/architecture.md`: prod-write path diagram annotation (dev → apply
  queue → prod) in the Data flows section owned by this change's tasks.
- `MVP-SCOPE.md`: merge/CD deferred tier narrowed to "PR merge jobs +
  secret scoping"; the apply queue portion moves to in-scope with status.

## Risks / Trade-offs

- [Pool FIFO not guaranteed by Airflow] → D4 verification task + priority
  fallback; last-writer-wins correctness itself is protected by D3's
  manifest refresh regardless of start order.
- [Prod-state race between manifest refresh and a dev build reading prod
  for defer] → refresh is atomic-ish (object store put); stale reads yield
  a conservative build, never corruption.
- [Validation rule breaks existing prod-target specs] → explicit migration
  note; sample spec unaffected (targets dev).
- [Per-dev DuckDB files accumulate in `volumes/warehouse/dev/` ] →
  disposable volume, documented; GC deferred.
- [State compare false negatives (`state:modified` misses a change)] →
  same known semantics CI already relies on; documented, not mitigated.

## Migration Plan

Additive: existing dev/CI flows unchanged (`OFFTAKE_DEV_USER` unset →
`ci` target as today). The one behavior change — prod-target validation —
is announced in `docs/job-spec.md` with a one-line fix (`apply: true`).
Rollback = revert the validation rule and pool wiring; apply jobs then
target prod as ordinary builds (pre-change behavior).

## Open Questions

- Whether a scheduled nightly job should ever write prod directly (dbt
  Cloud deploy-job style) or must always route through apply — this change
  follows the stated product rule (apply only); if a scheduled full-prod
  build is wanted later it becomes an explicit spec amendment.
- Dev identity source for UI-triggered runs (session header vs query
  param) — deferred to the control-plane UI change; `OFFTAKE_DEV_USER`
  remains the seam.
