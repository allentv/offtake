# Tasks

## 1. Profile rendering

- [x] 1.1 Add `bigquery_output()` with required `OFFTAKE_DB_PROJECT`/`_DATASET`/`_KEYFILE` and a fixed `service-account` method, and verify tests asserting the rendered dict carries `method`, `project`, `dataset`, `keyfile` and **no** `path`.
- [x] 1.2 Add `redshift_output()` reusing `OFFTAKE_DB_HOST`/`_NAME`/`_USER`/`_PASSWORD` with optional `_PORT`/`_SSLMODE`, and verify tests asserting `host`, `port`, `dbname`, `user`, `password`, `sslmode` with no `path`, plus the optional defaults when unset.
- [x] 1.3 Add `snowflake_output()` with required `OFFTAKE_DB_ACCOUNT`/`_WAREHOUSE`/`_NAME`/`_USER`/`_PASSWORD` and optional `OFFTAKE_DB_ROLE`, and verify tests asserting `account`, `warehouse`, `database`, `user`, `password`, `role` only when set, with no `path`.
- [x] 1.4 Extend `WAREHOUSE_TYPES`/`SERVER_WAREHOUSE_TYPES` and replace `server_output()`'s binary fall-through with a type → builder dispatch, and verify tests that each new type is selectable, an unknown type still fails naming the variable and accepted values, and the renderings for unset/`duckdb`/`postgres`/`databricks` are byte-identical to before.
- [x] 1.5 Verify incomplete configuration fails before any build: one test per type asserting the `ProfileError` names **every** missing required variable at once (the existing `', '.join(missing)` contract), and that the CLI path exits 2.
- [x] 1.6 Extend the stack-held `examples/sample_project/profiles.yml` inline-ifs (`redshift` joins the shared connection gates; gated `bigquery`/`snowflake` fields with `method` fixed to `service-account`) and mirror the per-type cases in `tests/test_sample_profile.py` (fields render for dev and prod, inactive fields inert-empty, a missing required variable names itself), keeping every existing template assertion green.

## 2. Environment plumbing and docs

- [x] 2.1 Pass the new `OFFTAKE_DB_*` variables and `OFFTAKE_WAREHOUSE_TYPE` through `docker-compose.yml` to the runner and DAG services, and verify `docker compose config -q` passes.
- [x] 2.2 Pass the same variables through `charts/offtake/values.yaml` and its templates (from the existing Secret), and verify `helm template charts/offtake` renders them and the CI chart lint stays green.
- [x] 2.3 Wire BigQuery's keyfile mount so `OFFTAKE_DB_KEYFILE` resolves inside the runner container (compose volume + chart mount), and verify `docker compose config -q` shows the file where the path points.
- [x] 2.4 Document the three new types — env variables, required vs. optional, and the rendered fields — in `docs/architecture.md`, `docs/ci.md`, `docs/install.md`, `docs/kubernetes.md`, and `docs/migrate-from-dbcloud.md`, and verify `mise run docs-build` passes with no dead links.

## 3. Integration checks

- [x] 3.1 Run `uv run ruff check && uv run pytest -q && uv run pyrefly check` and verify 0 errors / all tests pass, including the file-length budget for `profiles.py` and `test_profiles.py`.
- [x] 3.2 Run `openspec validate add-multi-warehouse-selection --strict` and `openspec validate --specs`, and verify both pass.
- [x] 3.3 For each of the three types, run `dbt debug` against a minimal profile inside the runner image (`docker compose run --rm runner`) and verify the output reports the adapter loaded (`Debugging adapter type: <type>`) and fails only on the unreachable/absent credentials — never on an unsupported type.

## Workflow follow-up

- On explicit user instruction: `openspec archive add-multi-warehouse-selection --yes`,
  then `openspec validate --specs`, commit (impl → docs → archive groups) and
  push with the pre-commit gate green.
