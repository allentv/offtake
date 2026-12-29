# Tasks

## 1. Job spec extensions (foundation)

- [x] 1.1 Add optional `freshness` and `docs_refresh` boolean fields (default false) to `src/offtake/jobspec.py` — `Job` dataclass, known-key allowlist, type validation — and extend `tests/test_jobspec.py` so both fields parse, default to false, and reject non-boolean values. Verify: `uv run pytest tests/test_jobspec.py` passes including the new cases.
- [x] 1.2 Update `docs/job-spec.md` (field table, example) and `examples/sample_project/offtake.jobs.yml` (nightly opts into both fields) so the documented spec parses. Verify: a test/`uv run python -c` loads the sample spec and reports `freshness`/`docs_refresh` true on `nightly`.

## 2. Alerts module (independent of DAG work)

- [x] 2.1 Implement `src/offtake/alerts.py`: Slack webhook POST via stdlib `urllib` (JSON payload with job name, run id, outcome, log link), final-attempt-only guard, "unconfigured channels" path that logs one warning and returns without raising, warn-level notification for freshness. Unit tests with a mocked opener (no network). Verify: `uv run pytest tests/test_alerts.py` passes.
- [x] 2.2 Document alert env vars (`OFFTAKE_SLACK_WEBHOOK_URL`, `AIRFLOW__SMTP__*`, behavior when unset) in `docs/install.md` env table and the new `docs/alerting.md` note. Verify: docs render; env vars named exactly as implemented.

## 3. Airflow adapter + DAG rendering

- [x] 3.1 Implement `src/offtake/orchestrators/airflow.py`: `AirflowAdapter` satisfying the `OrchestratorAdapter` protocol — `validate` (delegates to job-spec validation), `deploy` (validate + reconcile semantics, no file generation per design D1), `trigger`/`status` against the Airflow REST API with basic auth from env — plus **pure** spec→DAG render functions (one DAG per job; BashOperator dbt command lines from `Job.dbt_args()`; `default_args` retries from `OFFTAKE_JOB_RETRIES`, default 1; failure callback attached). Unit tests mock HTTP; render functions tested without airflow installed. Verify: `uv run pytest tests/test_airflow_adapter.py` passes.
- [x] 3.2 Implement the thin `dags/offtake_jobs.py` discovery module (import render functions, scan mounted `offtake.jobs.yml`, build DAGs) and wire it so `dags/` stays free of generated files. Verify: `uv run python -c "import ast; ast.parse(open('dags/offtake_jobs.py').read())"` and a unit test that the discovery function maps two specs to two DAG definitions using the package render functions.
- [x] 3.3 Update `src/offtake/orchestrators/__init__.py` Protocol docstring and `docs/architecture.md` (interface section + diagram annotation) to the validate/reconcile `deploy` semantics recorded in design D1. Verify: docs and docstring both say validate/reconcile; `uv run pytest` still green.

## 4. Alerting + freshness wiring in the DAG layer

- [x] 4.1 Wire `alerts.failure_callback` into the render functions' task args, and add the freshness render path: opted-in jobs get a `dbt freshness` task after a successful build, plus a post-step that reads `target/freshness.json` and sends warn-level notifications (malformed/missing file → log warning, do not fail). Unit tests cover: callback attached by default, freshness task present only when opted in, warn parsing (warn/error/absent). Verify: `uv run pytest` for these tests passes.
- [x] 4.2 Add the `docs_refresh` render path: final task runs `offtake docs build` with an all-success trigger rule (never after a failed run). Unit test asserts task presence/absence per job field and trigger rule. Verify: `uv run pytest` passes.

## 5. Derived Airflow image + compose wiring (M2)

- [x] 5.1 Create `airflow/Dockerfile` (apache/airflow base pinned in compose + `dbt-oss` + offtake package) and switch `docker-compose.yml` `airflow` service to build it; startup runs `airflow db migrate`, creates the fixed API user (env-configured password, design D3), then starts webserver+scheduler; pass through `OFFTAKE_JOB_RETRIES`, `OFFTAKE_SLACK_WEBHOOK_URL`, `AIRFLOW__SMTP__*`, project/artifacts/warehouse mounts, and alert env. Verify: `docker compose config -q` passes and `docker compose build airflow` succeeds.
- [x] 5.2 Update `docs/install.md` and `docs/architecture.md` service table (derived image, API user, env vars) and mark the Airflow-pin note as evaluated. Verify: docs match the compose file exactly (service names, env names, ports).

## 6. Sample project, stack boot, integration

- [x] 6.1 Configure sample freshness (v2 freshness config in `examples/sample_project` models/schema) and verify the freshness path for real: `dbt freshness` runs after build, warn/error behavior matches the data-freshness spec. Verify: a local run of the nightly job's commands exits 0 with freshness results in `target/freshness.json`.
- [x] 6.2 Run the full stack acceptance: `docker compose up` → bootstrap → DAG visible via API → manual trigger completes a dbt run → history observable → failure path logs the unconfigured-alerting warning exactly once. Verify: each spec scenario in `specs/orchestration/spec.md` is demonstrated by a recorded command + observed output.
- [x] 6.3 Amend `MVP-SCOPE.md` (alerting into scope, milestones M1/M2/M4 status) and refresh README status block. Verify: no doc still lists alerting as a non-goal.
- [x] 6.4 Integration gate: `uv run pytest` (whole suite green), `docker compose config -q`, `bash -n pipelines/reference-ci.sh`, and `openspec validate add-scheduling-alerting --strict` all exit 0. Verify: commands run and exit 0.

## Workflow follow-up

- Archive the change with `openspec archive add-scheduling-alerting` after review (moves deltas into `openspec/specs/`).
- Verify the archived specs with `openspec list --specs`.
