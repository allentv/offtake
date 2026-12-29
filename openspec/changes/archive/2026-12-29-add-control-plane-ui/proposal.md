# Proposal

## Why

Offtake has no web control plane: the working surfaces today are the CLI, the
raw Airflow UI, and a generated static docs site. Analytics engineers moving
off dbt Cloud would have to relearn scheduling, run-debugging, and freshness
workflows under unfamiliar chrome — mirroring dbt Cloud's key screens, layout,
and navigation removes that learning curve.

## What Changes

- **App shell (React + Vite SPA, TypeScript)**: persistent left-nav shell
  mirroring dbt Cloud's area → list → detail → settings hierarchy, breadcrumb
  context, and cross-cutting conventions (status chips, dense filter-chip
  tables, tabs over pages). Served as a static build behind the existing Caddy
  proxy under a new route.
- **Control-plane API (small Python service)**: read-mostly JSON over the
  existing state — job specs (`offtake.jobs.yml`), run state/history (Airflow
  REST API), and persisted artifacts (manifest/run_results/freshness under the
  D7 layout). Write actions limited to trigger/rerun, delegating to the
  existing `OrchestratorAdapter`.
- **Monitoring-first screens** mirroring dbt Cloud:
  - **Jobs list** — name, schedule, last-run status, next run, Run-now action;
    filter chips (job/environment/status).
  - **Job detail** — overview tiles (success rate, recent durations), run
    history tab, read-only job settings.
  - **Run history** — project-wide runs with dbt Cloud's filter-chip toolbar
    and provenance columns (status, trigger, timing, commit/selection).
  - **Run detail** — status header with rerun actions, step timeline, log
    viewer, per-node results faceted by outcome (Success/Failure/Warning/
    Skipped), artifact links.
  - **Source freshness** — `freshness.json` results table (resource,
    max_loaded_at, age vs warn/error thresholds, Pass/Warn/Error status).
- **Status vocabulary parity**: run states surface dbt Cloud's names
  (Queued, Starting, Running, Success, Error, Cancelled) mapped from the
  orchestrator's states, so filters and chips read identically.
- **Deferred to follow-up changes** (recorded, not built here): Catalog/
  resource explorer, lineage graph, notification & environment settings
  screens, and login/auth screens. Also: per-user dev identity for
  UI-triggered runs — `add-dev-isolation-prod-apply` deferred that seam
  (`OFFTAKE_DEV_USER`) to this change, but it needs the user concept the
  auth/login screens introduce first.

## Capabilities

### New Capabilities

- `app-shell` — the UI's persistent navigation, layout regions, environment
  context, and shared interaction conventions (chips, tables, tabs, empty
  states) that every screen builds on.
- `run-monitoring` — jobs list, job detail, run history, and run detail
  screens: surfacing schedules, run state/history, logs, per-node results,
  and trigger/rerun actions.
- `freshness-reporting` — presenting `dbt freshness` results per source with
  thresholds and Pass/Warn/Error status.

### Modified Capabilities

- none (the `orchestration`, `run-alerting`, and `data-freshness` deltas
  landed as main specs when `add-scheduling-alerting` was archived; this
  change neither modifies nor duplicates them).

## Impact

- Affected code: new `web/` (SPA), new control-plane API module, new compose
  service + Caddy route, CI (Node build step), docs (`docs/`).
- Depends on: `add-scheduling-alerting` (Airflow adapter's trigger/status and
  a booted stack) for run data; job spec v1 and artifact layout D7 as
  read-only inputs.
- Contracts untouched: job spec `version: 1`, CLI exit codes, D7 artifact
  layout.
- Out of scope: Catalog/lineage, settings/notification screens, auth/login,
  multi-project/account hierarchies (single-project compose MVP).
