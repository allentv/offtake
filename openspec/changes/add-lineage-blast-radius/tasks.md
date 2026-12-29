# Tasks

## 1. Selection persistence (backend)

- [ ] 1.1 Add `src/offtake/lineage.py`: `record_selection()` shells
  `dbt ls --select state:modified` and `state:modified+` with the given
  state dir, writes `target/selection.json` as
  `{"modified": [...], "modified_downstream": [...]}`; a `dbt ls` failure
  logs a warning and writes nothing (never raises); verify with unit
  tests covering success, mocked `dbt ls` non-zero exit, and no-state
  cases (`tests/test_lineage.py`).
- [ ] 1.2 Call `record_selection()` from `cmd_ci_build` when `has_state`,
  before the build; verify with a `tests/test_cli.py` test asserting
  `target/selection.json` exists after a mocked state-based `ci build`
  and is absent after a mocked full build.
- [ ] 1.3 Add the `offtake selection record --project … --state-dir …`
  subcommand (exit 0 success, 2 config error, per the CLI exit-code
  contract); verify with `tests/test_cli.py` arg-parsing and exit-code
  tests plus `uv run offtake selection record --help` smoke.
- [ ] 1.4 Chain `offtake selection record` into the state-carrying DAG
  commands (`_apply_command`, state-aware `_build_command` in
  `orchestrators/airflow.py`) using the same state dir as the build;
  verify with existing `tests/test_airflow_adapter.py` /
  `tests/test_airflow_apply.py` command assertions extended to expect
  the chained subcommand.
- [ ] 1.5 Copy `selection.json` in `snapshot_run()` when present;
  verify with a `tests/test_snapshot.py` case where the file exists and
  one where it does not (no failure either way).

## 2. API endpoints

- [ ] 2.1 In `lineage.py`, implement manifest discovery (newest run
  snapshot manifest → local artifact-store env manifest via
  `artifacts.manifest_path` → None; s3 roots are out of scope) and
  `graph_payload()` stripping to `{nodes, edges}` with an mtime-keyed
  cache; verify with unit tests using a fixture manifest: payload field
  set, edge direction, cache invalidation on mtime change.
- [ ] 2.2 Implement `blast_radius()` — read a snapshot's
  `selection.json` + `manifest.json`, BFS the child-map closure with a
  visited set; verify with unit tests: linear chain, diamond (visited
  set), missing selection → not-found signal, selection ids absent from
  the manifest tolerated.
- [ ] 2.3 Wire `GET /api/lineage` and `GET /api/runs/{run_id}/blast-radius`
  into `route_request` with the standard 404 error envelope; verify with
  `tests/test_webapi_lineage.py` (new file, keeps every test file under
  the 500-line gate): 200 payloads, 404 no-manifest, 404 no-snapshot,
  404 no-selection, 405 POST, unknown-run id traversal rejection.
- [ ] 2.4 Update `docs/ui.md`: both endpoints in the routes table and
  one screen row for Lineage; verify the documented example responses
  match the tests' payloads.

## 3. Lineage screen (frontend)

- [ ] 3.1 Add `web/src/features/lineage/types.ts` + API client calls in
  `api.ts` for `/api/lineage`, `/api/runs/{id}/blast-radius`,
  `/api/runs/{id}/results`; verify with vitest client tests asserting
  URL paths and error-envelope handling.
- [ ] 3.2 Implement the ranked layout in `graph.ts` (longest-path
  ranking, barycenter ordering, edge paths, fit-to-bbox math incl.
  single-node/empty degenerate cases); verify with deterministic
  vitest unit tests on a fixture graph (ranks correct, fit handles
  empty highlight).
- [ ] 3.3 Render the SVG screen: nodes per resource type (distinct
  shape/badge + legend), edges, wheel/drag zoom-pan, node click →
  downstream-closure highlight (dimmed rest) with per-type counts;
  verify with jsdom tests: highlight set matches expected closure,
  counts correct, leaf-node selection shows only itself.
- [ ] 3.4 Deep-link state: `?node=` and `?run=` query params restore
  selection/run context on load and update on interaction; run context
  overlays node outcomes from `/api/runs/{run_id}/results` using the
  run-monitoring outcome vocabulary; verify with jsdom router tests
  (load URL with params → state restored; failed test node shows
  Failure).
- [ ] 3.5 Add `/lineage` route + "Lineage" nav entry under Data sources
  in `router.tsx`/`App.tsx` keeping `/data-sources` (Freshness)
  unchanged; verify with vitest navigation tests and that the existing
  app-shell tests still pass (`pnpm test`).
- [ ] 3.6 Empty/error states per the app-shell spec (no manifest yet →
  empty state; API error → notice + retry); verify with jsdom tests
  for both paths.
- [ ] 3.7 Scale check: render a generated 1,000-node fixture and a
  50-node blast radius; verify the test asserts completion and node
  count, and the viewport fits the ≤50-node highlight without pan
  (fit-bbox unit assertion). Record manual browser FPS observation in
  the PR description.
- [ ] 3.8 Update `docs/ui.md` screens table with the Lineage route and
  its query params; verify the documented route renders in `pnpm dev`.

## 4. Run-detail entry point

- [ ] 4.1 Probe selection presence for the run-detail blast-radius
  action (call `GET /api/runs/{id}/blast-radius` once: 200 → show
  action, 404 → hide; avoids a third endpoint); verify with jsdom test
  of RunDetail showing/hiding the action per response.
- [ ] 4.2 Link opens `/lineage?run=<run_id>` with modified nodes
  highlighted; verify with router test asserting navigation and that
  the lineage screen requests the blast radius.

## 5. Sample project & docs integration

- [ ] 5.1 Add one `exposure:` to `examples/sample_project` (a dashboard
  downstream of `my_second_dbt_model`) so the graph demonstrates
  blast radius reaching consumers; verify
  `uv run offtake ci prepare --project examples/sample_project` parses
  and the exposure appears in `target/manifest.json` and on the
  screen.
- [ ] 5.2 Document the blast-radius workflow in `docs/ci.md`
  (selection.json is recorded on state-based builds; caveats pointer to
  dbt's state-comparison caveats); verify the commands in the doc run
  as written.

## 6. Integration verification

- [ ] 6.1 Run the full gate `mise run check` (ruff + pytest + pyrefly)
  and `cd web && pnpm test && pnpm build`; all green.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied (`openspec archive`), then verify the archived specs.
