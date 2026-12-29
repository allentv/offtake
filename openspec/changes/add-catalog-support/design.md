# Design

## Context

- Offtake runs **dbt-oss 2.0.15** (dbt v2 engine). Verified in this repo's
  sample project: `--write-catalog` on `dbt build` writes
  `target/catalog.json`; `dbt docs generate` does **not** write it in v2 —
  and silently ignores `--write-catalog` when passed to `docs generate`.
  So today `offtake docs build` yields no catalog at all.
- The artifact store (D7) is two file tuples that both copy loops iterate:
  `_ARTIFACT_FILES` in `artifacts.py` (bind-mount `store_run_artifacts`
  and s3 `upload_artifacts`), mirrored by `webapi.ALLOWED_ARTIFACTS` for
  downloads. Env dirs `<root>/<project>/<env>/` double as dbt `--state`
  directories (`_state_dir`).
- The API layer is pure-function routing with a standard 404 envelope;
  `/api/lineage` established the "read newest persisted artifact, 404 when
  absent" pattern.
- Verified against dbt-oss 2.0.15: a state directory that also contains
  `catalog.json` behaves identically for `dbt ls --select state:modified+`
  and `dbt build --defer --state` — dbt reads only `manifest.json` (it
  already tolerates `run_results.json` there). No state plumbing conflicts.
- Also verified: a **failed** build still writes `catalog.json`
  (warehouse state, not run outcome), and DuckDB exposes only a
  `has_stats` stat — columns/types are the payload, not statistics.
- The `add-lineage-blast-radius` change has been archived (landed): the
  `app-shell` nav now reads `(… Data sources → Freshness, Data sources →
  Lineage)`; the delta here extends that current text.

See proposal.md — Why for motivation; specs/data-catalog/spec.md for the
behavior contract.

## Goals / Non-Goals

**Goals:**

- Catalog generation rides existing build invocations — no extra dbt call,
  no job-spec change.
- Persistence, API, and UI each change at exactly one seam, following the
  patterns the lineage/freshness work already validated.
- Degrade gracefully everywhere: no catalog yet, old artifacts, unreadable
  file → empty state / 404 envelope, never a 500 or blank screen.

**Non-Goals:**

- Per-run catalog history (run snapshots stay `manifest` +
  `run_results` + `selection`).
- Job-spec opt-in flag for generation (always-on, like dbt platform v2).
- Consuming Docs-v2's Parquet `info_schema/v1/` index — `catalog.json` is
  the versioned external contract (schemas.getdbt.com, Apache 2.0).
- dbt state bootstrap for a fresh stack (separate concern; see
  proposal.md — Out of scope).
- Statistics-heavy presentation (DuckDB has none to show).

## Decisions

**D1 — Generate with `--write-catalog` on the two build commands.**
Add the flag to `cmd_ci_build`'s `["build", …]` (cli.py) and
`_build_command` (orchestrators/airflow.py).
*Alternatives:* (a) attach to `offtake docs build` — impossible in v2,
verified: `docs generate` ignores the flag; (b) a separate
`dbt compile --write-catalog` DAG task — an extra invocation and task
edge for zero benefit; (c) job-spec flag `catalog: true` — churns the
v1 spec surface and diverges from dbt platform, which refreshes catalog
on every run unconditionally. Cost of always-on is milliseconds on DuckDB
(sample build with catalog: ~0.9s total).

**D2 — Persist by extending `_ARTIFACT_FILES` alone.**
One tuple entry; both copy loops already `continue` when a file is absent,
which is exactly the spec's "artifacts from before the change still
persist" behavior. Prod publish (`artifacts push` after apply) and
dev-identified persistence (`store_run_artifacts`) pick it up with no new
code paths.

**D3 — API reads env dirs, not run snapshots; prod-preferred freshness
rule.** `GET /api/catalog`: serve `<root>/<project>/prod/catalog.json`
when present, else the newest `*/*/catalog.json` by mtime, else the
standard 404 envelope (malformed JSON → same envelope).
*Alternatives:* newest-across-envs only — rejected: frequent dev builds
would flip the screen between `dbt_<user>` schemas and prod, and dbt
Cloud's Catalog shows the deployed environment; prod-only — rejected: a
fresh stack that has only ever run dev builds would show an empty screen
(spec scenario: fresh-stack fallback).

**D4 — Serve the parsed catalog as-is, not a stripped projection.**
The endpoint returns the parsed JSON object (same shape family as the
existing artifact-download payload). Catalogs are far smaller than
manifests (sample: 1.7 KB; scales with relations × columns, not project
complexity). *Alternative:* strip to screen fields server-side — premature;
can be introduced later without changing the spec (payload contents for
the screen are already normative, extra keys are not).

**D5 — New `web/src/features/catalog/` screen at `/catalog` +
`/catalog/{unique_id}`.** List = dense table (shared `DataTable` /
`FilterBar` primitives per react-conventions) over relations (name,
schema, type) with a text filter; detail = column table (name, type,
comment, ordinal) + relation metadata. Nav entry under **Data sources**
(→ Catalog), matching the app-shell delta. Deep-linkable like every other
screen. *Alternative:* fold columns into the lineage node panel — rejected
as the primary surface (bury-the-browse-use-case), kept later as a
cross-link, which needs no spec change.

**D6 — State-dir cohabitation is a non-event.** `catalog.json` lands in
the same env dirs used as `--state`; verified dbt ignores it (Context).
No changes to `_state_dir`, `fetch_manifest`, or the apply chain;
`fetch_manifest` stays manifest-only because dbt's state contract needs
only the manifest.

## Risks / Trade-offs

- [Dev catalogs compete for "newest"] → mitigated by D3's prod-preferred
  rule; fallback only matters pre-first-apply.
- [Failed build writes a catalog that predates/partially reflects the
  failure] → accepted and spec'd: the catalog is warehouse metadata, not
  a run outcome (dbt's own semantics); the run's verdict still comes from
  `run_results.json`.
- [Unpinned `dbt-oss` in runner images; flag is dbt-v2-only] → flag
  verified on 2.0.15 (what installs today); if a future engine drops it,
  the build fails loudly at the flag — and the API/screen degrade to the
  spec'd 404/empty state if catalogs stop arriving.
- [Large monorepo catalogs make a big JSON response] → acceptable per D4;
  trim to a projection later without spec change.
- [Two deltas touching `app-shell` nav] → resolved: lineage change has
  landed; this delta is written against the current spec text.

## Migration Plan

Deploy = rebuild the runner and airflow images (code-only change); no
data migration. First build after deploy produces each environment's first
catalog; until then the screen shows its spec'd empty state and the API
its 404 envelope. Rollback = revert the code; leftover `catalog.json`
files are inert extra files in the artifact layout (dbt state and both
copy loops tolerate them).

## Open Questions

- Should run detail eventually link a run's catalog (would modify
  `run-monitoring`)? Deferrable — no current requirement references it.
- Should the catalog screen expose dev-environment catalogs explicitly
  (env switcher)? Deferrable — the fallback rule covers discovery; an
  env filter would be additive to the spec later.
