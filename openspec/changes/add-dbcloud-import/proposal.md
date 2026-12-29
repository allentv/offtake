# Proposal

## Why

Offtake is the self-hosted replacement for dbt Cloud, but the highest-cost
part of switching is re-typing every existing Cloud job — schedules,
selections, deferrals — into `offtake.jobs.yml` by hand, with no way to
know which Cloud features do not survive the translation. A dbt Cloud
importer plus a "leave Cloud in an afternoon" runbook turns migration from
a re-implementation into a review-and-approve step.

## What Changes

- **New CLI command** `offtake import dbt-cloud-jobs --project <dir>`:
  primary path reads an exported dbt Cloud jobs JSON file (`--file`);
  optional `--cloud-token` fetches jobs directly from the Cloud Public API
  (secondary path). Output is written to `offtake.jobs.yml` (`--out`
  overridable); an existing output file is refused without `--force`
  (exit 2), per the CLI exit-code contract.
- **Mapping table as a normative artifact**: for each dbt Cloud job
  attribute, either the spec v1 field it maps to, or the explicit
  "unsupported → warning" outcome. No Cloud feature is ever dropped
  silently; every unmappable attribute produces a named warning on stderr.
- **Strict-validation guarantee**: emitted YAML uses only keys
  `parse_job_spec()` accepts (version 1, known job fields only); the spec
  delta proves it with a worked input→output example.
- **Deterministic idempotency**: re-running the importer against an
  existing output refuses without `--force` (warn + exit 2); with
  `--force` it performs a name-keyed deterministic merge — imported jobs
  upserted, manually authored jobs preserved, re-running the same input
  yields a byte-identical file.
- **Companion runbook (spec-level)**: import artifacts via the dbt Cloud
  Artifacts API → `offtake artifacts seed-state` (existing, docs/ci.md),
  manual environments/secrets steps, and verification via `offtake ci build`
  state comparison. The docs file itself is implementation work.
- **Out of scope (recorded, not built)**: environments/secrets import
  automation (post-MVP), webhook/CI-config import (CI wiring stays with the
  CI vendor per contract policy), and any change to the jobspec schema.

## Capabilities

### New Capabilities

- `migration`: bringing an existing dbt Cloud deployment onto Offtake —
  the dbt Cloud jobs → `offtake.jobs.yml` mapping (including warnings for
  unsupported features), import command behavior (input validation,
  exit codes, overwrite/merge semantics), and the leave-Cloud runbook's
  verification contract.

### Modified Capabilities

(none — the importer consumes the existing jobspec v1 contract and the
existing `seed-state` behavior without changing either)

## Impact

- **Code**: new `import` subcommand group in `src/offtake/cli.py` and a
  new importer module (Cloud jobs JSON parsing, mapping, warning
  emission, deterministic YAML writing); tests alongside the existing CLI
  and jobspec test suites. No changes to `jobspec.py`, `webapi.py`,
  orchestrators, or artifact store.
- **Docs**: new runbook page (e.g. `docs/migrate-from-dbcloud.md`) plus a
  pointer from `docs/ci.md`'s seed-state section; `docs/job-spec.md`
  unchanged (schema untouched).
- **Contracts**: reuses exit codes 0/2 and the strict-validation rules of
  `parse_job_spec()`; output format is plain YAML (human-authored config).