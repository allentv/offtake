# Proposal

## Why

dbt Cloud's state features (slim CI, deferral, state comparison) work from day
one because Cloud always holds each environment's last-run manifest. A fresh
Offtake stack has no prod manifest until the first successful apply: CI
degrades to full builds with a warning and apply fails outright, and dbt Cloud
refugees expect state comparison to just work. The deferral machinery itself
already exists (`offtake ci build` auto-defers, job-spec `defer: true`,
apply compares against prod) — but the bootstrap gap was explicitly deferred
from `add-catalog-support`, and the consumption rules live only in `docs/`,
not in any spec.

## What Changes

- **State bootstrap**: a new `offtake artifacts seed-state --file <path>
  [--env prod] [--force]` command that imports an externally produced dbt
  `manifest.json` — a local `target/manifest.json` or one downloaded from
  dbt Cloud's Artifacts API — into `<root>/<project>/<env>/manifest.json`,
  for both filesystem and `s3://` artifact roots. After seeding, the existing
  CI deferral and apply state comparison work immediately, no code changes to
  those paths.
- **Bootstrap validation**: the file must parse as a dbt manifest (JSON
  object carrying `metadata.project_name`, matching the `dbt_project.yml`
  name); a bad or mismatched file exits `2` with nothing written. Replacing an
  existing environment manifest requires `--force`.
- **New `state-management` capability**: spec-codifies the non-apply state
  contract that today exists only in `docs/ci.md`, `docs/job-spec.md`, and
  code — the prod manifest as state source (D7), deferred job runs
  (`defer: true` → `--defer --state <prod manifest>`), CI state comparison
  (auto `state:modified+`, explicit `--select` override preserved), graceful
  degradation when no manifest exists, and the bootstrap itself.

No behavior changes to `ci build`, orchestrated jobs, or apply — they already
consume `<root>/<project>/prod/manifest.json`; seeding simply makes it
present on a fresh stack.

## Capabilities

### New Capabilities

- `state-management`: dbt state outside the apply path — the state source of
  truth, bootstrapping it onto a fresh stack, deferral for orchestrated jobs
  and CI builds, and graceful degradation when no state exists yet.

### Modified Capabilities

_None._ Existing requirements (`prod-apply` state comparison,
`dev-isolation` per-developer baselines, `data-lineage` selection recording,
`data-catalog` artifact layout) are unchanged and not duplicated.

## Impact

- **Code**: `src/offtake/cli.py` (new `artifacts seed-state` subcommand),
  `src/offtake/artifacts.py` (seed helper for local + s3 roots), `tests/`.
- **Docs (same change, per repo rules)**: `docs/ci.md` recovery path,
  `docs/architecture.md` bootstrap step, `MVP-SCOPE.md` acceptance note on
  artifact-volume recovery.
- **No changes**: job spec schema (`version: 1` untouched), orchestrator
  adapters, apply pool, artifact layout (D7).

**Out of scope**: per-job deferral targets (dbt Cloud lets a job defer to any
environment; Offtake's consumers read prod state, with `OFFTAKE_STATE_DIR`
as the existing escape hatch) and seeding anything beyond `manifest.json`
(dbt's `--state` reads only the manifest).
