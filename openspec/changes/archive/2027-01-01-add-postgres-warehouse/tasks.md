# Tasks

## 1. Adapter provisioning (verify first)

- [x] 1.1 Build the runner image and check `dbt --version` lists the
  Postgres adapter; if `dbt-oss` doesn't bundle it, add `dbt-postgres`
  to the pip layer in `runner/Dockerfile` and `airflow/Dockerfile`
  (design D5). Verify: `docker build -f runner/Dockerfile .` then
  `docker run --rm <image> dbt --version` shows Postgres.

## 2. Env contract in the sample profile

- [x] 2.1 Add the type switch to `examples/sample_project/profiles.yml`:
  `OFFTAKE_WAREHOUSE_TYPE` selects duckdb (default, byte-identical
  output today) or postgres (`OFFTAKE_DB_*` fields, no `path:` on the
  postgres outputs), covering `dev`, CI schema, and `prod` targets
  (design D1/D2). Tests render the profile under each env combination:
  default unchanged, postgres selected, missing var → configuration
  error naming the variable. Verify:
  `uv run pytest -q -k profile`

## 3. Type-aware renderer

- [x] 3.1 Make `profiles.py` `render_target`/`dev_workspace`
  warehouse-type aware: server types render schema-only isolation from
  the same derived env (`OFFTAKE_DEV_SCHEMA`), duckdb output unchanged;
  `warehouse_root`/`ensure_workspace_dir` no-op for server types
  (design D3). Unit + property tests: per-developer schema always,
  distinct schemas for distinct users, no file fields for postgres,
  duckdb rendering byte-identical to the existing fixtures. Verify:
  `uv run pytest tests/test_properties.py -q` plus the profiles tests.

## 4. Scope records

- [x] 4.1 Update `MVP-SCOPE.md` D6 (Postgres delivered, no longer
  deferred) and the `docs/ci.md` env table with the warehouse
  connection row (`OFFTAKE_WAREHOUSE_TYPE`, `OFFTAKE_DB_*`). Verify:
  documented var names match the profile and renderer exactly.

## 5. Integration check

- [x] 5.1 Full gate green after the last change: `mise run check` (the
  dev-isolation spec scenarios for server warehouses are pinned by the
  render tests; a live Postgres build runs in the `add-k8s-deployment`
  smoke test — record the cross-reference). Gate green 2026-01-01:
  ruff + 1047 pytest + pyrefly 0 errors. Cross-reference recorded here
  and in design D6 / MVP-SCOPE D6: live Postgres build proof belongs to
  the `add-k8s-deployment` smoke test.
