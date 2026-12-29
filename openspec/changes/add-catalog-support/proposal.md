# Proposal

## Why

dbt Cloud's hosted **Catalog** (browse every relation, its columns, and their
actual warehouse types) is one of the screens Offtake promises as a drop-in
replacement, but the control-plane UI deferred it
(`add-control-plane-ui` out-of-scope list) and nothing in the stack persists
dbt's `catalog.json` at all: the artifact store carries only
`manifest.json` + `run_results.json`, and — verified against the pinned
engine (dbt-oss 2.0.15) — `offtake docs build`'s `dbt docs generate` no
longer writes `catalog.json` in dbt v2. Without this change, column types
and warehouse metadata exist nowhere in Offtake except inside the static
docs site.

## What Changes

- **Every dbt build writes the catalog**: the CI build path and the DAG's
  `dbt build` task pass `--write-catalog`, so `target/catalog.json` exists
  after every build attempt (dbt writes it even when the build fails —
  verified — because it reflects warehouse state, not run outcome).
- **The catalog artifact persists per environment** (D7): `catalog.json`
  joins the artifact-file tuple, so it lands in
  `<root>/<project>/<env>/` under both the bind-mount and s3/RustFS store
  roots, is published by `offtake artifacts push` on prod applies, and is
  kept by dev-identified builds automatically — no new plumbing, both copy
  loops iterate the same tuple.
- **New API endpoint** `GET /api/catalog` in `offtake.webapi`: the newest
  persisted catalog payload (same freshness rule as `/api/lineage`), with
  the standard 404 envelope when no catalog has been produced yet.
- **New Catalog screen** in the control-plane UI: a dense, filterable list
  of the project's relations (name, schema, type) opening a detail view of
  columns — name, warehouse data type, comment, ordinal — deep-linkable and
  joining the left navigation; explicit empty state before the first build
  produces a catalog.
- **Out of scope** (recorded, not built here): catalog viewing per historical
  run / in run snapshots, a job-spec opt-in flag (generation is always-on,
  matching dbt platform v2), statistics-heavy presentation (DuckDB exposes
  only `has_stats` today), column-level lineage (`--static-analysis strict`,
  already deferred by `add-lineage-blast-radius`), and consuming the
  Docs-v2 Parquet `info_schema/v1/` index instead of the versioned
  `catalog.json` contract.
- **Out of scope**: dbt **state bootstrap** — how a fresh stack seeds its
  first prod `manifest.json` for `--defer --state` (today: CI degrades to a
  full build with a warning; apply fails with an actionable error). State
  setup is otherwise already built and spec'd (`prod-apply`,
  `dev-isolation`), and this change needs no new state plumbing: dbt's
  `--state` reads only `manifest.json` and — verified against dbt-oss
  2.0.15 — tolerates `catalog.json` in the state dir, so the catalog rides
  the existing D7 env layout unchanged. Seeding the first prod state is a
  candidate for its own exploration/proposal.

## Capabilities

### New Capabilities

- `data-catalog`: generating dbt's `catalog.json` on every build path,
  persisting it per environment in the artifact store, serving it through
  the control-plane API, and presenting it as a browsable Catalog screen —
  the self-hosted counterpart of dbt Cloud's Catalog.

### Modified Capabilities

- `app-shell`: the persistent navigation requirement enumerates the
  top-level areas; the Catalog area joins that enumeration (and the
  breadcrumb hierarchy alongside Lineage, which
  `add-lineage-blast-radius` also extends).

## Impact

- **Build path**: `src/offtake/cli.py` (`cmd_ci_build` adds
  `--write-catalog`) and `src/offtake/orchestrators/airflow.py`
  (`_build_command`) — additive flag only; exit codes, job spec
  `version: 1`, and the docs-refresh task are untouched.
- **Artifact store**: `src/offtake/artifacts.py` — one tuple entry
  (`_ARTIFACT_FILES`), covering `store_run_artifacts` and
  `upload_artifacts`; layout `<root>/<project>/<env>/catalog.json` extends
  contract D7 without changing it.
- **API**: `src/offtake/webapi.py` — new pure-function GET route; no
  socket-test pattern changes.
- **Frontend**: new `web/src/features/catalog/` screen + route in
  `web/src/app/router.tsx` + nav entry, following the patterns validated by
  the jobs/runs/freshness screens (react-conventions skill applies).
- **Tests**: `tests/test_cli.py`, `tests/test_artifacts.py`,
  `tests/test_webapi*.py` (catalog route + degradation cases), vitest for
  the screen.
- **Docs**: `docs/ui.md` (screen + endpoint rows), `docs/architecture.md`
  (artifact-store file list, data-flow note).
- **Sequencing**: touches the same surfaces (webapi routes, router, nav)
  as the in-progress `add-lineage-blast-radius` change — implement after it
  lands to avoid conflicting deltas on `app-shell`.
- No breaking changes: new flag, new optional artifact file, new endpoint,
  new screen.
