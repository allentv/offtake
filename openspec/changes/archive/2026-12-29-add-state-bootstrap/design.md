# Design

## Context

State consumption is already built and needs no new plumbing:

- `offtake ci build` (`cli.py:cmd_ci_build`) resolves the prod state dir
  (local or `s3://`), fetches the manifest for object-store roots, and runs
  `--defer --state` with a default `state:modified+` selection, degrading to
  a full build with a warning when no manifest exists (`ArtifactStoreError`
  → exit 2).
- The Airflow adapter (`airflow.py:_build_command` + `_usable_state_dir`)
  injects `--state` for `defer: true` jobs from `OFFTAKE_STATE_DIR` or the
  local `<root>/<project>/prod/`, warning and dropping `--defer` when absent.
- Apply jobs fetch prod state via `fetch_prod_state` and fail with an
  actionable error when none exists (`prod-apply` spec).

The only missing piece is how the *first* prod `manifest.json` comes to
exist — explicitly out of scope in the archived `add-catalog-support`
change. dbt's `--state` reads only `manifest.json` (verified against
dbt-oss 2.0.15 there), so an imported manifest is sufficient.

## Goals / Non-Goals

**Goals:**

- An operator can seed any environment's `manifest.json` from a file, on
  both filesystem and `s3://` roots, with validation and overwrite
  protection.
- The docs-only contracts for job deferral and CI state comparison become
  spec'd behavior (new `state-management` capability).

**Non-Goals:**

- Changing CI, job, or apply consumption paths — they already read the
  manifest location seeding writes.
- Seeding `run_results.json`/`catalog.json` or a full artifact set.
- Per-job deferral targets beyond the existing prod state +
  `OFFTAKE_STATE_DIR` override (see proposal).
- Verifying full manifest schema compatibility; dbt fails a build against a
  bad manifest with its own error, which is the authoritative check.

## Decisions

**D1 — New subcommand `offtake artifacts seed-state`, not a `state` group.**
Seeding is a store write, exactly like `artifacts ensure`/`artifacts push`;
one subcommand keeps the CLI surface at three `artifacts` verbs.
*Alternatives:* a new top-level `offtake state` group (more surface for one
operation); reusing `artifacts push` (it uploads `target/` from a dbt
project — wrong source, since the seed file may come from another machine or
dbt Cloud).

**D2 — Flags: `--file <path>` (required), `--env` (default `prod`),
`--force`.** `--env` defaults to prod because prod is the state every
consumer reads, but maps straight onto the D7 layout so seeding a dev
baseline (a stated `dev-isolation` use case) costs nothing. `--force` makes
replacement explicit: existing prod state drives CI and apply results, so it
must never be clobbered silently.

**D3 — Validation is structural, keyed on `metadata.project_name`.**
Accept: file parses as a JSON object containing `metadata.project_name`.
Reject (exit 2, nothing written): unparseable/non-object JSON, missing
project name, or a name differing from the target project's `dbt_project.yml`
name (resolved via the existing `_project_identity`, the same key that
stages the artifact store — a manifest from another project must never land
under this project's key). *Alternative:* full manifest-schema validation —
rejected as a moving target across dbt versions; dbt itself is the schema
authority at build time.

**D4 — Write path: a symmetric helper in `artifacts.py`.** Add
`seed_manifest(src_file, root, project, env, force)`: local root → atomic
write into `artifact_dir(...)`; `s3://` root → single `put_object` under
`s3_artifact_prefix(...)`. Complements the existing `fetch_manifest`; does
not reuse `store_run_artifacts` (built for whole `target/` directories).
CLI prints the written location on stderr, like `artifacts push`.

**D5 — Consumers are untouched; bootstrap is explicit, never automatic.**
No hook in `ci prepare` or deploy that writes shared prod state — seeding
mutates what CI and apply compare against, so it stays an operator action.
The spec delta codifies the existing CI/job deferral behavior as written
(grounded in `cli.py`/`airflow.py`) rather than folding it into
`orchestration`, keeping all non-apply state concerns in one capability.

## Risks / Trade-offs

- [Seeded manifest is stale or from a different warehouse] → project-name
  match plus explicit `--force` for replacement; state comparison trusts the
  manifest by design (same trust as an apply-published one).
- [Manifest from an incompatible dbt version] → structural validation only;
  dbt errors clearly at the next build. Mitigated by seeding the artifact
  the project's own dbt version produced (documented in `docs/ci.md`).
- [Specs written from code may drift from tested behavior] → each scenario
  in the delta maps to a unit test in tasks.md.

## Migration Plan

Additive only: no schema bump (`version: 1` unchanged), no layout change
(D7 unchanged), no deprecations. Rollback = revert the commit; seeded
manifests are ordinary artifacts and can be deleted harmlessly.

## Open Questions

None.
