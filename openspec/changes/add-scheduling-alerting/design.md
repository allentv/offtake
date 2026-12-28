# Design

## Context

Job specs (`version: 1`, `docs/job-spec.md`) are validated by `offtake.jobspec`
but nothing consumes them: `OrchestratorAdapter` exists as a Protocol with no
implementation, `dags/` is an empty mount, and the compose `airflow` service
runs stock image contents with no dbt. Alerting/freshness are absent (and
alerting was a §4 non-goal — see proposal). The runner image (M0 ✓) proves
`dbt-oss` + DuckDB works; the RustFS artifact store (✓) gives state
comparisons their prod manifest. See proposal.md for motivation; specs at
`specs/{orchestration,run-alerting,data-freshness}/spec.md` for contracts.

## Goals / Non-Goals

**Goals:**

- One generic mechanism turns any mounted job spec into scheduled + manual
  runs with history, retries, alerts, freshness, and docs refresh.
- The whole loop boots from `docker compose up` on a fresh clone (M2).
- Additive-only changes to job spec v1 and existing CLI contracts.

**Non-Goals:**

- Airflow 3.x evaluation (pinned 2.10.5 for this tranche; adapter isolates it).
- Multi-tenancy/auth for the Airflow UI; secrets management beyond env vars.
- Dagster adapter (unchanged interface; built later).
- Merge/CD job semantics and per-environment secret scoping (deferred tiers).

## Decisions

### D1: Generic discovery DAG module, not generated DAG files

One checked-in module (`dags/offtake_jobs.py`) discovers every mounted
`offtake.jobs.yml` at Airflow parse time using the shared
`offtake.jobspec` module and renders one DAG per job.

- **Why:** the spec stays the single source of truth — edits and removals
  reconcile on the next DAG re-parse with no deploy step, no generated/stale
  files, and no runtime write access to `dags/`.
- **Alternative rejected:** generating one file per job on `deploy` (literal
  reading of the current Protocol docstring) — adds a write path, stale-file
  cleanup, and a sync problem for zero user-visible benefit in compose.
- The `OrchestratorAdapter.deploy` docstring is updated to "validate and
  reconcile" semantics; this is a code-contract wording change recorded here,
  not a job-spec change.

### D2: dbt runs inside the Airflow container (same image contents as runner)

DAG tasks execute dbt via the `offtake` CLI in a derived Airflow image
(`apache/airflow` base + `dbt-oss` + offtake package), against the mounted
project. The `runner` image remains the CI/manual entrypoint.

- **Why:** compose-native, no docker socket, no daemon privileges.
- **Alternatives rejected:** DockerOperator (mounts `/var/run/docker.sock` into
  the scheduler — privilege-escalation anti-pattern for a product default);
  KubernetesPodOperator (MVP is compose, D4); in-process `dbt` Python API
  (doesn't exist in v2 — it's a binary).

### D3: Trigger/status via Airflow REST API with a fixed service user

`trigger`/`status` map to `POST /api/v1/dags/{dag_id}/dagRuns` and
`GET .../{dag_run_id}` with basic auth. Startup creates a known
`offtake` API user (env-configured password) alongside `airflow db migrate`.

- **Why:** the API is the stable seam the adapter contract promises;
  `airflow standalone`'s random admin password would make `trigger`
  unusable from outside.

### D4: Alerting = stdlib Slack callback + native Airflow email

`dags/offtake_alerts.py` posts JSON to `OFFTAKE_SLACK_WEBHOOK_URL` with
`urllib` (no provider packages). SMTP uses Airflow's native
`AIRFLOW__SMTP__*` + task `email` flags. Callbacks fire only on the **final**
attempt (`ti.try_number == ti.max_tries + 1`) so retries don't alert-storm.
With no channel configured: run proceeds, one warning logged (spec).

### D5: Freshness and docs refresh are additive job-spec fields

`freshness: bool` (default false) → a second task runs `dbt freshness` after a
successful build; error-level breaches fail the task (Airflow retries +
failure alert per D4); warn-level results are read from
`target/freshness.json` by a post-step that sends a warning notification.
`docs_refresh: bool` (default false) → final task runs `offtake docs build`,
all-success trigger rule (no refresh on failure, per spec).

- **Why fields, not global env flags:** explicit, versioned, visible in the
  spec file users already review; both default off so existing specs stay
  valid (no v1 bump — unknown-key lists extended instead).

### D6: Retry count is deployment-level, not job-level

`OFFTAKE_JOB_RETRIES` (default `1`) feeds DAG `default_args`. Keeps job spec
v1 lean; per-job retries can be a later additive field if demanded.

## Risks / Trade-offs

- [Airflow 2.10.5 is pinned but unevaluated vs 3.x] → all Airflow calls live
  in the adapter module + `dags/offtake_jobs.py`; version bump touches one layer.
- [Derived Airflow image duplicates runner build cost] → same base packages,
  compose layer caching; shared `runner/Dockerfile` deps stay in sync via CI
  build step.
- [DAG re-parse lag: spec edits appear on Airflow's periodic DAG re-import,
  not instantly] → acceptable for MVP; `deploy` validates eagerly so errors
  surface immediately; document refresh interval.
- [Warn-level freshness depends on `target/freshness.json` shape (v2)] →
  task reads it only after a successful `dbt freshness`; malformed/missing
  file logs a warning instead of failing the run.
- [Webhook URL/password in plain env] → MVP accepts it; secrets backends are
  out of scope (compose `.env` file, gitignored).

## Migration Plan

Additive only: existing job specs remain valid; CLI contracts unchanged;
compose gains services/env (rollback = revert compose + delete `dags/` module).
MVP-SCOPE.md is amended in the same change (alerting moves into scope,
milestones M1/M2/M4 marked). No data migration; artifact layout (D7) untouched.

## Open Questions

- Slack message payload shape (fields/templating) — cosmetic; can be settled
  during implementation without touching specs or task breakdown.
- Whether `docs_refresh` should eventually default-on for scheduled jobs —
  behavior-compatible later flip; not decided here.
