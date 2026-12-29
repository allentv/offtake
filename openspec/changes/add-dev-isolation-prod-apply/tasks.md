# Tasks

## 1. Job spec foundation

- [ ] 1.1 Add optional `apply: bool = False` to `Job` in
  `src/offtake/jobspec.py` with validation rules: `target: prod` without
  `apply: true` → `JobSpecError` naming the job; `apply: true` with a
  non-prod target → `JobSpecError`. Extend `tests/test_jobspec.py`: both
  fields parse/default/reject cases and both validation rules (error text
  names the job). Verify: `uv run pytest tests/test_jobspec.py` passes and
  the sample spec still loads.
- [ ] 1.2 Document the `apply` field and the prod-target rule in
  `docs/job-spec.md` (field table, example, **migration note**: existing
  prod-target specs must add `apply: true`), and add an apply job to
  `examples/sample_project/offtake.jobs.yml` (`target: prod`,
  `apply: true`, no schedule — manual apply demo). Verify: a
  `uv run python -c` load of the sample reports the apply job with
  `apply is True and target == "prod"`.

## 2. Dev isolation (design D1)

- [ ] 2.1 Extend `src/offtake/profiles.py` to render the dev target from
  `OFFTAKE_DEV_USER`: sanitized identifier → schema `dbt_<user>` and path
  `<warehouse root>/dev/<user>.duckdb`; unset/empty → today's target
  rendering unchanged (non-personal `ci`). Add the structural guard: when
  a dev identity is present the renderer never emits the prod path.
  Tests: two users yield distinct schema+path, sanitization of hostile
  input (`../allen`, spaces, unicode), unset is byte-identical to current
  output, guard rejects prod-path rendering attempts. Verify:
  `uv run pytest` for profiles tests, then full suite.
- [ ] 2.2 Persist per-developer dev artifacts under the D7 layout with
  environment segment `dev-<user>` (manifest/results after a
  dev-identified build), without changing CI or prod artifact keys. Read
  `src/offtake/artifacts.py` + `cli.py` first; keep the change to the
  environment-key derivation. Tests: dev-identified build writes
  `<root>/<project>/dev-<user>/manifest.json`; CI and prod keys unchanged.
  Verify: `uv run pytest` for artifacts/cli tests.

## 3. Apply render path (design D3/D4)

- [ ] 3.1 Render layer (`src/offtake/orchestrators/airflow.py`): apply
  jobs build `dbt build --select state:modified+ --defer --state <prod
  manifest> --target prod`; prod manifest read from the artifact store at
  the D7 prod key; missing prod manifest → task fails with an actionable
  message (no silent full build). Non-apply jobs render exactly as today.
  Tests: command line assertions for apply vs non-apply; missing-state
  error path. Verify: `uv run pytest tests/test_airflow_adapter.py`.
- [ ] 3.2 Success-only post-step: publish `target/manifest.json` as the
  new `<project>/prod/manifest.json` in the artifact store via the
  existing `offtake artifacts` machinery (skipped on failure so prod
  baseline keeps last-good state). Tests: publish invoked on success,
  skipped on failure. Verify: `uv run pytest`.
- [ ] 3.3 Compose: wire the object-store env into the airflow service
  (`OFFTAKE_ARTIFACTS_ROOT`, `AWS_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`,
  `AWS_SECRET_ACCESS_KEY`) and `depends_on: rustfs` (design D3 reversal of
  the earlier omission). Verify: `docker compose config -q` exits 0.
- [ ] 3.4 Pool wiring: apply-job tasks render with pool
  `offtake_prod_apply` (1 slot, configured in compose/env so the slot
  count is deployment-level like `OFFTAKE_JOB_RETRIES`); dev/CI tasks get
  no pool. Tests: pool present only on apply tasks, slot count from env
  default 1. Verify: `uv run pytest`.

## 4. Docs & scope (design D5)

- [ ] 4.1 Annotate the prod-write path in `docs/architecture.md` Data
  flows (dev parallel → apply queue → serialized prod write → manifest
  refresh); narrow the `MVP-SCOPE.md` deferred merge/CD tier (apply queue
  in scope, PR merge jobs + secret scoping still deferred) and refresh the
  README comparison row if it mentions merges. Verify: no doc still lists
  the apply queue as deferred/out-of-scope; env/service names match
  compose.

## 5. Acceptance & gate

- [ ] 5.1 Runtime acceptance, recorded command + observed output per spec
  scenario: (a) two dev-identified builds run concurrently → both succeed,
  distinct DuckDB files under `volumes/warehouse/dev/`, prod file
  untouched; (b) non-apply prod job → validation error naming the job, no
  orchestrator state change; (c) two applies triggered back-to-back →
  sequential (pool), second's state compare sees first's manifest; (d)
  no-change apply → success no-op; (e) failed apply → recorded failed,
  next queued apply proceeds; (f) apply runs appear Queued while waiting
  and identifiable as applies in history. Verify: evidence report matches
  every scenario in `specs/dev-isolation/spec.md` and
  `specs/prod-apply/spec.md`.
- [ ] 5.2 Integration gate: `uv run pytest` (whole suite),
  `docker compose config -q`, `bash -n pipelines/reference-ci.sh`, and
  `openspec validate add-dev-isolation-prod-apply --strict` all exit 0.

## Workflow follow-up

- Archive `add-scheduling-alerting` first (its deltas own
  `orchestration`/`run-alerting`/`data-freshness`), then this change, per
  `openspec list` ordering.
