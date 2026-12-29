# Proposal

## Why

Users cannot see the blast radius of a change: the lineage graph already
exists in every persisted `manifest.json` (`parent_map`/`child_map`), and the
change's downstream reach is already computed on every state-based CI run
(`state:modified+`) only to be discarded — so nobody can answer "what will
this PR break?" from the browser. The control-plane UI explicitly deferred
lineage (`add-control-plane-ui` design, out-of-scope list), leaving
`/docs/`'s static dbt site as the only graph, with no run-state overlay and
no change-awareness.

## What Changes

- New **Lineage screen** in the control-plane UI: an interactive,
  deep-linkable graph of the project's models, tests, sources, and
  exposures, rendered from a new API rather than the static docs site.
- New **blast radius**: selecting a node (or a run) highlights its
  downstream closure — the set of nodes a change can break — with counts
  (N models, M tests) and per-node run status overlay from the run's
  `run_results.json`.
- New **API endpoints** in `offtake.webapi`: a stripped lineage graph
  derived from a run snapshot's `manifest.json`, and a run-scoped blast
  radius derived from the run's persisted `state:modified` /
  `state:modified+` selections (`selection.json`, recorded at build time
  by `offtake ci build` / state-based builds).
- **Persist the selection**: state-based builds additionally record
  `dbt ls --select state:modified[--+]` output into the run snapshot so the
  read path never re-implements dbt's state-diff semantics (and their
  documented caveats).
- **Nav integration**: the Lineage screen joins the left navigation;
  run detail links to the blast radius of runs that carried a state-based
  selection.
- Out of scope for this change: column-level lineage (needs
  `--static-analysis strict` on every build — later phase), on-demand
  diffing of arbitrary manifest pairs, and replacing the `/docs/` site.

## Capabilities

### New Capabilities

- `data-lineage`: serving the lineage graph and run-scoped blast radius
  from persisted artifacts, and presenting them as an interactive,
  deep-linkable screen with downstream-closure highlighting that stays
  responsive at ~1,000 nodes.

### Modified Capabilities

- `app-shell`: the persistent navigation gains the Lineage screen (the
  requirement enumerates the top-level areas and breadcrumb hierarchy).
- `run-monitoring`: run detail gains an entry point to the blast radius of
  a state-based run's selection (requirement covers run detail's contents).

## Impact

- **API**: `src/offtake/webapi.py` — two new GET routes
  (`/api/lineage`, `/api/runs/{run_id}/blast-radius`); pure-function
  routing keeps the no-socket test pattern.
- **Build path**: `src/offtake/cli.py` (`cmd_ci_build` /
  state-based build) records `selection.json` alongside run artifacts;
  `src/offtake/snapshot.py` copies it into the run snapshot (new
  `RESULT_FILES` entry).
- **Frontend**: new `web/src/features/lineage/` screen + route in
  `web/src/app/router.tsx`; hand-rolled ranked-SVG layout, no new runtime
  dependency (scale target: ≤1,000 nodes in a graph, ≤50 in a typical
  blast radius; focus rendering on the selected subgraph keeps that cheap).
- **Tests**: `tests/test_webapi*.py`, `tests/test_cli.py`,
  `tests/test_snapshot.py`, vitest for the new screen.
- **Docs**: `docs/ui.md` (screens + endpoints table),
  `docs/ci.md` (selection persistence), `MVP-SCOPE.md` if the accepted
  risks list changes.
- No breaking changes: new endpoints, new optional artifact file, new
  screen; job spec `version: 1` untouched.
