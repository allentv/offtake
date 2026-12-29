# Tasks

## 1. Catalog generation on build paths

- [ ] 1.1 Add `--write-catalog` to the CI build invocation in
      `src/offtake/cli.py` (`cmd_ci_build`) and extend the mocked-dbt CLI
      test to assert the flag appears on the `build` command — verify:
      `uv run pytest tests/test_cli.py` passes with the new assertion.
- [ ] 1.2 Add `--write-catalog` to `_build_command` in
      `src/offtake/orchestrators/airflow.py` and extend the adapter test
      asserting the rendered bash command — verify: `uv run pytest
      tests/test_airflow_adapter.py` passes with the flag asserted.

## 2. Artifact persistence

- [ ] 2.1 Add `"catalog.json"` to `_ARTIFACT_FILES` in
      `src/offtake/artifacts.py` and unit-test `store_run_artifacts`
      copies it when present and succeeds without it when absent —
      verify: `uv run pytest tests/test_artifacts.py` covers both cases.
- [ ] 2.2 Extend the s3-path artifact test to assert `catalog.json` is
      uploaded when present and skipped when absent — verify:
      `uv run pytest tests/test_artifacts.py` passes.

## 3. Catalog API

- [ ] 3.1 Implement `GET /api/catalog` per design D3 — prod catalog
      preferred, newest non-prod catalog as fallback, standard 404
      envelope for absent or unparseable catalog — with tests covering
      all four cases — verify: `uv run pytest
      tests/test_webapi_catalog.py` passes.
- [ ] 3.2 Document the endpoint in the `docs/ui.md` endpoints table —
      verify: the row names `GET /api/catalog` with its fallback rule.

## 4. Catalog screen

- [ ] 4.1 Create `web/src/features/catalog/` with the list screen at
      `/catalog` (dense table: relation name, schema, type; text filter),
      wired into `web/src/app/router.tsx` and the left nav under Data
      sources — verify: `cd web && npm test` passes for list render,
      filtering, and deep link.
- [ ] 4.2 Add the relation detail route `/catalog/{unique_id}` showing
      columns (name, warehouse type, comment, ordinal) plus relation
      metadata — verify: `cd web && npm test` passes on a fixture
      payload, including a direct-URL load.
- [ ] 4.3 Implement the empty state (API 404 → message explaining a
      build produces the catalog) and the error notice with retry per
      the app-shell convention — verify: `cd web && npm test` covers
      both states, `npm run build` (tsc) stays clean.
- [ ] 4.4 Add the Catalog screen row to the `docs/ui.md` screens table —
      verify: row lists route `/catalog` and its API source.

## 5. Integration

- [ ] 5.1 End-to-end smoke against the sample project: run a build with
      the new flag, confirm `target/catalog.json` is produced and
      persisted under `<root>/<project>/<env>/` in bind-mount mode, and
      that `GET /api/catalog` returns its relations — verify: the webapi
      test harness (or a scripted run) returns the sample models' columns.
- [ ] 5.2 Run the full gate `mise run check` (ruff, pytest, pyrefly) and
      `cd web && npm test && npm run build` — verify: all exit 0.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied (`openspec archive`).
- Verify the archived result (delta specs merged into `openspec/specs/`).
