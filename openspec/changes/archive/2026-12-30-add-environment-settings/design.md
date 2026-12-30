# Design

## Context

`artifacts.py` owns the D7 layout (`<root>/<project>/<env>/…`) with helpers
for both root kinds (`artifact_dir`, `s3_artifact_prefix`, `is_s3_uri`) but
no listing primitive — nothing today enumerates environment keys.
`webapi.py` serves `GET /api/jobs` (job spec) and per-file reads; the SPA
aggregates endpoints client-side. `OFFTAKE_JOB_RETRIES` is read by the
Airflow adapter, not by `ui-api`.

## Goals / Non-Goals

**Goals:**

- A read-only environment overview composed from one new listing helper and
  one new endpoint, reusing `GET /api/jobs` for the matrix.

**Non-Goals:**

- Any write: no editing, seeding, or cleanup from the screen — the screen
  *reports* and *points at* CLI commands (`artifacts seed-state`) rather
  than performing store mutations from the browser.
- New job-spec fields or changes to D7.

## Decisions

**D1 — `artifacts.list_environments(root, project)` as the single listing
primitive.** Filesystem root: scan `<root>/<project>/` for directories;
`s3://` root: one `list_objects_v2(…, Delimiter="/")` over the project
prefix, then per-environment prefix listings for `manifest.json` /
`catalog.json` presence and `LastModified`. Returns
`(env, has_manifest, has_catalog, last_written)` per key. *Alternative:*
hardcode `prod` + `dev-*` — misses CI keys and anything an operator seeded;
the store is the source of truth.

**D2 — Bootstrap status is derived, not stored.** `prod` manifest present →
seeded with its timestamp; absent → the screen renders the
`offtake artifacts seed-state` command from static copy alongside the
"full builds until seeded" consequence. No new state anywhere.

**D3 — Context fields come from what `ui-api` can know, made honest.**
Artifacts root (path or `s3://` prefix) from `artifacts_root()`; dev
identity from `artifacts.dev_environment()`; retry default from
`OFFTAKE_JOB_RETRIES` — and compose must pass that variable to `ui-api`
(one-line compose addition) so the displayed default matches the
orchestrator's actual override instead of lying.

**D4 — The job → environment matrix needs no new API.** The frontend joins
the `GET /api/jobs` payload (target, apply, freshness, defer flags) into
the matrix; server-side duplication would drift from `/api/jobs`.

**D5 — Frontend**: `web/src/features/settings/environments/`, router entry
(deep-linkable before the nav change lands), reusing the app-shell
empty/error conventions; read-only means no mutation controls are rendered.

## Risks / Trade-offs

- [s3 listing needs `ListBucket`, which push/fetch don't exercise] → an
  AccessDenied surfaces as the error envelope → screen error state (spec'd);
  document the permission next to the endpoint in `docs/ui.md`.
- [Latency on slow object stores] → a handful of bounded list calls on a
  rarely opened settings screen; acceptable.

## Migration Plan

Additive helper, endpoint, compose env line, and route. Rollback = revert.

## Open Questions

None.
