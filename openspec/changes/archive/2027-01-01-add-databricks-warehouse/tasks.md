# Tasks

## 1. Renderer seam

- [x] 1.1 Add `databricks` to the type table in `src/offtake/profiles.py`
      (`DATABRICKS_TYPE`, `WAREHOUSE_TYPES`, env constants
      `OFFTAKE_DB_TOKEN`/`OFFTAKE_DB_HTTP_PATH`, the databricks required
      set reusing `OFFTAKE_DB_HOST`/`OFFTAKE_DB_NAME`) and verify by test:
      `warehouse_type()` accepts `databricks` and still rejects an unknown
      type with the standard configuration error.
- [x] 1.2 Add `databricks_output()` plus the `SERVER_WAREHOUSE_TYPES` /
      `is_server_warehouse()` predicate and rewire the `== POSTGRES_TYPE`
      branches (`warehouse_root`, `dev_workspace`, `render_target`,
      prod/dev paths); verify by tests that duckdb and postgres rendering
      is byte-identical to before (existing tests unchanged) and that a
      databricks dev workspace renders schema-only with no file `path`.
- [x] 1.3 Implement the databricks fail-early path (missing required env →
      configuration error naming the variable); verify by test that each
      of the four required variables unset produces that error, and that
      the postgres required-set behavior is untouched.

## 2. Sample profile + in-image parse proof

- [x] 2.1 Extend `examples/sample_project/profiles.yml`: narrow `path` to
      `== 'duckdb'`, gate databricks fields on `== 'databricks'` across
      dev and prod outputs; verify by building the runner image and
      running `dbt parse` inside it for all three types (`unset`,
      `postgres`, `databricks` — each with its required env set) plus one
      invalid type that must fail.
- [x] 2.2 Verify the inert-empty tolerance holds: `dbt parse` succeeds on
      the `databricks` target with no Postgres variables set and vice
      versa, in the same runner container.

## 3. Opt-in live smoke

- [x] 3.1 Create `pipelines/databricks-smoke.sh` gated on
      `OFFTAKE_DATABRICKS_SMOKE=1` plus the four connection variables;
      verify without credentials that the script refuses immediately
      (exit non-zero, usage message, no network) and `bash -n` passes.
- [x] 3.2 Run the smoke against the founder's free Databricks account
      (`dbt debug` + one-model build through a SQL warehouse); verify the
      captured log shows a successful connection and built model, and
      record the result in the change (evidence for the proposal's probe
      claims).

      **Evidence (2027-01-01):** `pipelines/databricks-smoke.sh` exited 0
      against workspace `dbc-885286b9-35cd.cloud.databricks.com` —
      `dbt debug` connection OK (2.9s, `adapter type: databricks (remote)`),
      then `dbt build --select my_first_dbt_model` created view
      `analytics.main.my_first_dbt_model` plus `not_null`/`unique` tests,
      3/3 success (6.3s), on the Serverless Starter Warehouse
      (`/sql/1.0/warehouses/9fe939e3e80eebf8`, started via API from
      STOPPED, stopped again after the run). Two operator notes that
      confirm the proposal's claims rather than contradict them: the
      workspace has no `default` catalog (`SHOW CATALOGS` → `analytics`,
      `learn_get_started_de_allentv4u`, `raw`, `samples`, `system`; the
      build ran in `analytics`), and a scope-restricted token 403s every
      warehouse endpoint — the smoke's token needs the `sql` scope (a
      plain workspace PAT has it).

## 4. Docs and records

- [x] 4.1 Add the databricks rows to `docs/ci.md` and `docs/install.md`
      env tables (four required variables, type value); verify
      `mise run docs-build` passes with no dead links.
- [x] 4.2 Update the README warehouse comparison row (no more "Databricks
      et. al. after" for Databricks) and add the MVP-SCOPE D6 record;
      verify by reading both files that no stale claim remains.
- [ ] 4.3 Run the full gate `mise run check` and verify 0 errors across
      ruff, pytest, and pyrefly.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied
  (`openspec archive add-databricks-warehouse --yes`).
- Verify the archived result (`openspec validate --specs`).
