# Proposal

## Why

Offtake's biggest gap against dbt Cloud's daily-use functionality is scheduling:
job specs (`offtake.jobs.yml`) are validated but inert — nothing renders them
into Airflow, so the stack cannot do the single most common thing Cloud users
do: schedule a dbt job, watch it run, and get told when it fails. Alerting and
freshness were deferred as non-goals; with alerting now in scope, the
scheduling → run → notify loop can close in one tranche.

## What Changes

- **Airflow orchestrator adapter (M1)**: implement `OrchestratorAdapter` so
  job specs drive real DAGs — `validate`, `deploy`, `trigger`, `status` backed
  by the Airflow REST API; scheduled and manual runs execute dbt in the runner
  image with the job's selection args.
- **Stack boot (M2)**: `docker compose up` brings the full loop up end-to-end —
  DAG visible in the Airflow UI, a manual trigger runs the sample project.
- **Post-run docs refresh (M4)**: successful prod runs regenerate the docs
  site so `/docs/` always reflects the last deployed state.
- **Run alerting**: job failures (including failing dbt tests) notify a
  configurable Slack webhook and/or SMTP email via Airflow failure callbacks.
- **Freshness checks**: a scheduled `dbt freshness` job per job-spec entry
  (opt-in) whose warn/error thresholds surface through the same alerting path.
- **MVP-SCOPE amendment**: alerting moves from §4 non-goals into scope;
  milestone table updated (M1, M2, M4 in this change).

## Capabilities

### New Capabilities

- `orchestration` — job specs rendered into an orchestrator: validation,
  deploy/sync, manual and scheduled triggering, run status, retries, and
  post-run hooks (docs refresh).
- `run-alerting` — notifications for failed runs (dbt test/build failures
  included) and freshness threshold violations, with configurable
  Slack-webhook and/or SMTP channels.
- `data-freshness` — opt-in freshness checks scheduled alongside jobs,
  evaluated by the engine's `dbt freshness`, thresholds honored.

### Modified Capabilities

- none (no specs exist yet — this change creates the project's first specs).

## Impact

- Affected code: `src/offtake/orchestrators/` (new Airflow adapter),
  `src/offtake/cli.py` (trigger/status/refresh entry points if needed),
  `docker-compose.yml` (alert env vars, dags mount), new `dags/` module,
  sample project (`offtake.jobs.yml`, freshness config), docs
  (`docs/architecture.md`, `MVP-SCOPE.md`).
- Depends on: existing contracts — job spec v1 (`docs/job-spec.md`), runner
  image (M0 ✓), RustFS artifact store (✓), CLI exit-code contract.
- Risk: Airflow version pin (2.10.5 in compose, unevaluated vs 3.x) — the
  adapter isolates version-specific calls behind `OrchestratorAdapter`.
- Out of scope: env-var/secret scoping per environment, Explorer-grade UI,
  merge/CD job semantics, Dagster adapter (interface unchanged, built later).
