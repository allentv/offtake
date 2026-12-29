# Proposal

## Why

Multiple analytics engineers sharing the stack today all build into one
warehouse file/schema: dev builds contend on DuckDB's single-writer lock,
cross-contaminate each other's schemas, and there is no defined path for
shipping changes to prod — concurrent "ship" attempts would overwrite each
other nondeterministically. Dev needs parallel isolation; prod needs exactly
one serialized write path with last-writer-wins ordering.

## What Changes

- **Per-developer dev isolation**: each engineer's builds run in their own
  schema namespace backed by their own dev database file (DuckDB's
  single-writer lock makes shared-file schema isolation illusory), rendered
  through the existing `profiles.py` target seam — config, not redesign.
  Dev builds run fully parallel and never queue behind each other.
- **Queued prod apply as the only prod writer**: a state-aware apply job —
  `dbt build --select state:modified+ --defer --state <prod manifest>`
  against the prod target — becomes the sole mechanism that writes to prod.
  Applies are queued FIFO through the orchestrator with a single execution
  slot, so concurrent ship requests serialize and the **last writer wins**
  against the then-current prod state. (dbt-oss 2.0.15 has no `dbt apply`
  subcommand — verified against the pinned runner image — so "apply" here
  means these orchestrated semantics, matching dbt Cloud's merge-job
  behavior.)
- **Job-spec extension**: an additive, optional way to declare a job as a
  prod-apply job (exact shape in design; no v1 bump), so apply jobs render
  with the prod target, state compare, and the single-slot queue by default.
- **MVP-SCOPE amendment**: the deferred merge/CD tier moves into scope for
  the apply-queue portion; per-environment secret scoping and full CD
  semantics remain deferred.

## Capabilities

### New Capabilities

- `dev-isolation` — per-engineer development builds: isolated schema/file
  targets, parallel execution, dev manifests usable as state-compare
  baselines, no cross-developer interference.
- `prod-apply` — the serialized state-aware apply path: only writer to
  prod, FIFO queue with last-writer-wins semantics, visible as ordinary
  runs in orchestration.

### Modified Capabilities

- none (this change adds capabilities rather than editing the deltas owned
  by `add-scheduling-alerting`; archive that change first so `orchestration`
  and friends exist in `openspec/specs/` before this one archives).

## Impact

- Affected code: `src/offtake/profiles.py` (per-user target rendering),
  `src/offtake/jobspec.py` (optional apply-job field), DAG render layer
  (pool slot, prod target/state args), compose (warehouse layout for dev
  files, pool config), docs (`job-spec.md`, `architecture.md`),
  `MVP-SCOPE.md`.
- Depends on: `add-scheduling-alerting` (adapter, pools, booted stack) — it
  must land first; this change stacks on top.
- Contracts: job spec stays `version: 1` (additive field only); CLI exit
  codes and D7 artifact layout untouched; prod write path change is
  behavioral, documented in `docs/job-spec.md` with a migration note if the
  apply-job field alters how existing specs run.
- Out of scope: per-environment secret scoping, PR/CI merge jobs beyond
  the existing `defer` behavior, multi-warehouse targets (D6 unchanged),
  control-plane UI surfacing (rides the run states the UI already shows).
