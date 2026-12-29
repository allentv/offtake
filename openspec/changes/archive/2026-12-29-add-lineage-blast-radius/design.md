# Design

## Context

- Every persisted `manifest.json` already carries the full graph
  (`parent_map`/`child_map`, node metadata); run snapshots land under
  `<mount>/runs/<dag_id>/<run_id>/` with `manifest.json` +
  `run_results.json` (`snapshot.py`), and `webapi.py` already reads them
  through the tested pure `route_request` function.
- State-based builds already compute dbt's own answer to "what changed"
  via `--select state:modified+ --state <prod manifest>`
  (`cli.py:124`, `_apply_command` in `orchestrators/airflow.py`); the
  selection itself is discarded after the build.
- The control-plane UI deferred lineage explicitly
  (`add-control-plane-ui` design, out-of-scope list); `/docs/` serves
  dbt's static site with its own graph but no run overlay and no
  change-awareness.
- Scale target (user-confirmed): projects up to ~1,000 nodes in the
  graph; a typical change's blast radius touches ≤50 nodes.
- Constraints: stdlib-only backend (PyYAML is the sole runtime dep),
  no new web runtime dependencies without a strong reason, tests
  deterministic without sockets/docker/dbt (the dbt subprocess is
  mocked), test files ≤500 lines.

## Goals / Non-Goals

**Goals:**
- Serve a stripped lineage graph and a run-scoped blast radius from
  persisted artifacts, with dbt's own state-diff result as the source of
  truth for "modified".
- One deep-linkable Lineage screen: node selection highlights the
  downstream closure with per-type counts; run context overlays node
  outcomes.
- Stay interactive at ~1,000 nodes; a ≤50-node blast radius fits the
  default viewport without panning.

**Non-Goals:**
- Column-level lineage (needs `--static-analysis strict` on every build —
  a later phase).
- Diffing arbitrary manifest pairs or recomputing `state:modified` at read
  time.
- Replacing or modifying the `/docs/` site.
- Surfacing non-Airflow CI runs (they have no run snapshots today; this
  change does not alter that).

## Decisions

### D1: Blast radius comes from a persisted `selection.json`, not a read-time diff

At build time, when a state manifest is available, run
`dbt ls --select state:modified` and `state:modified+` (same `--state`,
`--select` context as the build) and write both id sets to
`target/selection.json`. The API reads that file; it never shells out and
never reimplements state comparison (dbt documents caveats —
`var`/`env_var` changes, formatting-only edits — that we would otherwise
own).

- *Alternative: diff prod vs. branch manifests in Python.* Rejected:
  reimplements `state:modified` semantics and their caveats, and needs a
  manifest pair at read time that the read path may not have.
- *Alternative: derive everything from `run_results.json`.* Rejected:
  run_results has only what was *built* (conflates modified with
  downstream, and misses nodes skipped from the selection).
- Recording is **best-effort**: a `dbt ls` failure logs a warning and the
  build proceeds — a missing selection degrades to "no blast radius for
  this run", never a failed build.
- One shared helper (new `src/offtake/lineage.py`) called directly by
  `cmd_ci_build`; the DAG's state-carrying bash commands
  (`_apply_command`, state-aware `_build_command`) chain a new
  `offtake selection record` subcommand so the Airflow image records it
  with the identical state dir the build used.

### D2: Two thin endpoints in `webapi.py`, logic in `lineage.py`

- `GET /api/lineage` — newest run snapshot's manifest first, falling back
  to the local artifact store's env manifest (`artifacts.manifest_path`);
  404 error envelope when neither exists. Returns
  `{nodes: [{id, resource_type, name, path, materialization,
  description}], edges: [[parent, child], …]}` — only fields the screen
  uses (a 508 KB manifest for 7 nodes must not become the payload;
  multi-MB real manifests must not either).
- `GET /api/runs/{run_id}/blast-radius` — reads `selection.json` +
  `manifest.json` from that run's snapshot, computes the downstream
  closure server-side (iterative BFS over `child_map`, visited set),
  returns `{modified: [...], downstream: [...]}`; 404 envelope when the
  snapshot or selection is absent.
- Manifest parsing/stripping/closure logic lives in `lineage.py` with a
  tiny mtime-keyed cache (one manifest parsed once per request storm),
  keeping `webapi.py` (already 404 lines) routing-only.
- Node status overlay reuses the existing
  `GET /api/runs/{run_id}/results` — no third endpoint; the client joins
  statuses onto nodes by `unique_id`.

### D3: Hand-rolled ranked SVG, no graph library

- Layout: rank nodes by longest-path from roots (topological levels),
  order within rank by a barycenter pass to reduce crossings, render as
  SVG (`<rect>` nodes, cubic-bezier edges). ~100 lines, zero
  dependencies, deterministic — testable in jsdom.
- *Alternative: `dagre`/`elkjs`.* Better crossing reduction on huge
  graphs, but adds a runtime dependency and nondeterminism to a project
  whose frontend deliberately ships only react/react-router/cron-parser.
  Revisit only if hand-rolled output proves unreadable on real projects.
- *Alternative: canvas/WebGL rendering.* Premature at 1,000 nodes;
  several thousand simple SVG elements render and hit-test fine.
- Zoom/pan: minimal wheel + drag transform on a wrapper `<g>`; no
  library.

### D4: Blast radius drives the viewport

When a blast radius (or a node selection) is active, the viewport
auto-fits to the highlighted subgraph's bounding box + small margin —
that's what makes "≤50 nodes visible without panning" hold regardless of
graph size. The rest of the graph stays rendered but dimmed for context.
Fit math must handle the degenerate cases: single node, empty highlight
(no-op, keep current viewport).

### D5: Screen, routing, nav

- `web/src/features/lineage/` (`LineageScreen.tsx`, `graph.ts` layout,
  `types.ts`, tests) following the established feature layout.
- Route `/lineage` under a "Data sources" nav area alongside Freshness
  (existing `/data-sources` URL keeps working — it stays Freshness's
  address, so no deep link breaks).
- Query params are the deep-link state: `?run=<run_id>` (run context:
  status overlay + blast radius of that run) and `?node=<unique_id>`
  (selection restored on refresh). Run detail links to
  `/lineage?run=<run_id>` only when the run's snapshot has a
  `selection.json` (a cheap existence check the blast-radius endpoint
  already answers with 404/200; the detail screen knows from its own
  results payload — see tasks for the chosen probe).
- Per-type visual distinction (model/test/source/exposure): shape or
  badge + legend; statuses reuse the run-monitoring outcome vocabulary.

### D6: Selection persistence plumbing

- `snapshot.py`: copy `selection.json` when present alongside
  `RESULT_FILES` (unchanged tuple; one conditional extra copy).
- `cli.py`: `offtake selection record --project … --state-dir …`
  subcommand wrapping the `lineage.record_selection` helper (exit 0 on
  success, 2 on config/parse errors, matching the CLI exit-code
  contract); `cmd_ci_build` calls the helper directly when `has_state`.
- `artifacts.py` `_ARTIFACT_FILES` stays `manifest.json` +
  `run_results.json` — the selection is per-run UI data, not
  state-comparison state; CI artifacts don't need it (non-goal above).

## Risks / Trade-offs

- [dbt's state-comparison caveats hide a real change (`var`/`env_var`,
  formatting-only edits)] → Accepted: we surface exactly what dbt's CI
  selection does today, so the UI never claims *more* accuracy than the
  build it describes; documented in `docs/ci.md`.
- [`dbt ls` invocation adds ~0.5–1 s to state-based builds] →
  Best-effort, runs alongside the build's existing parse cost; failure
  only loses the overlay.
- [SVG render cost at ~1,000 nodes/edges] → Static elements, no
  per-frame animation; fit/zoom is a single transform. Verified by a
  jsdom test rendering a generated 1,000-node fixture (render completes,
  node count correct) — real-browser FPS measured manually once.
- [Newest-snapshot manifest is last-writer-wins across jobs] → Accepted:
  lineage shows the graph as of the latest run; per-run blast radius
  always reads its own snapshot, so run context stays exact.
- [Closure computed server-side duplicates client graph traversal] →
  Chosen anyway: the endpoint is the contract (usable by tests, CLI,
  future PR bots), and the client just highlights returned ids.

## Migration Plan

Purely additive: new module, two GET endpoints, one CLI subcommand, one
optional artifact file, one new screen + nav entry. No job-spec, artifact
layout (D7), or API breaking changes. Rollback = revert; old snapshots
without `selection.json` simply render no blast-radius entry point.

## Open Questions

- Should `GET /api/lineage` fall back to an `s3://` artifacts root
  (fetching the prod manifest through `artifacts.fetch_manifest`), or is
  local-root fallback enough for MVP? Affects only the no-runs-yet path;
  can be answered at implementation without changing requirements
  (the spec says "environment's stored manifest" either way).
- Exposures in the sample project (blast radius reaching BI consumers)
  — add as part of implementation or separately?
