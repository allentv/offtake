# Design

## Context

- `src/offtake/jobspec.py` is the orchestrator contract: `parse_job_spec`
  enforces `version: 1`, a known-key allowlist per job, 5-field cron, and
  the `target: prod` ⇔ `apply: true` pairing — any emitted key outside that
  allowlist is a hard failure (exit 2). The importer must therefore produce
  output that is valid *by construction*, and `load_job_spec` can be reused
  to validate an existing file before a `--force` merge.
- The CLI (see `src/offtake/cli.py`) is argparse with nested command groups
  (`ci`, `artifacts`, `selection`, `docs`), stderr diagnostics prefixed
  `offtake: …`, and the 0/1/2 exit contract (2 = configuration/parse error).
  `cmd_artifacts_seed_state` is the closest analogue: thin `cmd_*` wrapper,
  validation/merge/overwrite-refusal delegated to a module, every failure →
  `EXIT_CONFIG`.
- dbt Cloud's jobs JSON (JobDefinitionV2 / v4 shapes) carries: `name`,
  `description`, `state`, `job_type`, `execute_steps[]`, `schedule`
  (`cron`, date strategy `type`/`days`/`time`), `triggers` (webhook/schedule
  toggles), `settings` (`target_name`, `threads`), `generate_docs`,
  `run_compare_changes` + `compare_changes_flags`,
  `deferring_job_definition_id`/`deferring_environment_id`, `execution`,
  `run_lint`, account/project/environment ids, `dbt_version`.
- Contract policy: transport is a pluggable facet (file primary, Public API
  secondary); jobs stay code; YAML is human-authored config; the jobspec
  schema must not change in this change.

## Goals / Non-Goals

**Goals:**

- A single deterministic mapping layer: export JSON → (valid YAML, ordered
  warning list), testable without dbt, network, or a project checkout.
- Strict-validation safety enforced structurally: the writer can only emit
  allowlisted keys, and the reader must visit every input attribute so an
  unhandled one becomes a warning instead of disappearing.
- CLI surface that matches existing command-group conventions and the
  0/1/2 contract, with `--force` merge semantics that cannot lose
  hand-authored jobs.
- A runbook whose steps are existing, verified commands (`seed-state`,
  `ci build`) rather than new machinery.

**Non-Goals:**

- Importing environments, schemas, or secrets (manual runbook steps;
  automation is post-MVP).
- Importing webhooks, PR triggers, or CI-vendor config (CI wiring stays
  with the CI vendor; the importer only warns).
- Any change to the jobspec v1 schema, `parse_job_spec`, `webapi.py`, or
  orchestrator adapters.
- Bidirectional sync or re-export back to dbt Cloud.

## Decisions

**D1 — New `import` command group with a `dbt-cloud-jobs` subcommand.**
`offtake import dbt-cloud-jobs --project <dir> [--file | --cloud-token
--cloud-project-id] [--out] [--force]`, registered in `build_parser()`
exactly like the `artifacts` group. Rationale: a group leaves room for
future importers without renaming a top-level verb; an `artifacts`
subcommand was rejected because the output is project configuration, not
artifact-store state. The `cmd_*` function stays thin (build paths, call
module, print result, map errors → `EXIT_CONFIG`), mirroring
`cmd_artifacts_seed_state`.

**D2 — Mapping as a declarative registry, not if/else chains.** A new
module (`src/offtake/dbtcloud_import.py`) holds an ordered registry of
attribute handlers (`name`, `schedule`, `triggers`, `settings`,
`execute_steps`, `generate_docs`, `run_compare_changes`/`deferring_*`,
…) plus an explicit *ignored-metadata* set (`id`, `account_id`,
`project_id`, `job_type`, `dbt_version`, timestamps). The entry point
iterates **every key present in each input job**: registered → mapped,
known-ignored → skipped silently, otherwise → catch-all warning. This is
how "never silently dropped" becomes structural — adding a Cloud field
cannot be missed; it warns until someone registers it. The registry is the
code mirror of the spec's mapping table (specs/migration/spec.md), and a
test asserts they agree.

**D3 — One input seam: `load_jobs(source) -> list[dict]`.** The file path
reads and `json.loads` with shape validation (`jobs` a non-empty list of
objects, unique `name`s) → exit 2 on any violation. The secondary path
takes `--cloud-token` + `--cloud-project-id` (optional `--cloud-url`,
default `https://cloud.getdbt.com`) and GETs the project's job list,
`/api/v4/projects/{id}/jobs/`, with `Authorization: Bearer`, using stdlib
`urllib.request` — no new dependency (runtime deps are only pyyaml and
boto3). Both sources produce the identical structure handed to the mapper,
so mapping/warning behavior cannot fork between paths; auth/network/shape
failures all surface as the same configuration error (exit 2, nothing
written).

**D4 — Command parsing with `shlex`, never execution.** `execute_steps`
strings are tokenized (shell-quoting respected) and classified: a dbt
invocation (`dbt build|run|…`) contributes flags (`--select`/`-s`,
`--full-refresh`, `--target`); `dbt deps`/`dbt parse` emit an informational
note; anything else is a warning. Only the first dbt build/run command is
mapped; later ones warn. Importer code never spawns a process — Cloud
commands are untrusted text. `--target` in a command outranks
`settings.target_name` (disagreement warns); `target_name: dev` is omitted
since `dev` is the jobspec default.

**D5 — Warning channel and ordering.** Warnings go to stderr as
`offtake: warning: job '<name>': <attribute>: <outcome>`, emitted in a
stable order (input job order, then registry order within a job) so output
is diffable and byte-stable. Warnings never affect the exit code (0 on a
written file); errors use the existing `offtake: <msg>` form and exit 2.
Deleted jobs (`state: 2`) are skipped with a warning rather than dropped
from the record silently.

**D6 — Output write + idempotent `--force` merge.** Default output path is
`offtake.jobs.yml` under `--project`; `--out` overrides. Build an ordered
plain dict (`version`, `project`, `jobs`) and `yaml.safe_dump(...,
sort_keys=False)` so identical inputs serialize identically. Refusal
without `--force` happens *before* any write (warn + exit 2). With
`--force`: `load_job_spec` the existing file first (a file that fails
validation exits 2 untouched), then upsert imported jobs by `name` —
existing entries replaced in place, new ones appended in input order,
`version`/`project` kept from the existing file — and dump. Name-keyed
upsert in stable order is what makes re-runs byte-identical and protects
hand-authored jobs. Writing goes through a temp file + `os.replace` so an
interrupted run cannot half-overwrite a reviewed file.

**D7 — Prod-target handling lives in the mapper, not a post-pass.** When a
mapped job's resolved target is `prod`, the writer emits `apply: true`,
drops any `select` with a warning, and adds the prod-apply semantics
warning — keeping the emitted file valid under the `prod ⇔ apply` pairing
without ever calling `parse_job_spec` on invalid intermediate state.

**D8 — Runbook is docs-only.** `docs/migrate-from-dbcloud.md` (linked from
`docs/ci.md`'s seed-state section and the proposal's runbook requirements):
Artifacts API download → `offtake artifacts seed-state`; manual
environments/secrets checklist (why each produced an import warning);
`offtake ci build` state comparison as the verification gate before
decommissioning Cloud. No new code paths — the runbook composes existing
commands.

## Risks / Trade-offs

- [dbt Cloud adds/renames job attributes] → catch-all warning plus
  registry mirror test: unknown fields degrade to visible warnings, never
  to silent loss; fixing is a one-line registry entry.
- [`schedule.days` day-numbering vs POSIX cron DOW] → encoding is pinned
  by the spec but the numbering convention must be confirmed against the
  Cloud API docs during implementation (explicit task); the runbook's
  review step shows the emitted cron for human verification before any
  Cloud job is disabled.
- [`--force` merge surprises a hand-edited file] → existing file is
  validated first (exit 2 if it diverged), only `name`-colliding entries
  are replaced, everything else preserved; refusal is the default path.
- [Importing a Cloud prod job changes its semantics (apply pool,
  `state:modified+`)] → mandated warning per job plus runbook review step;
  alternative (skip prod jobs) rejected as silent data loss.
- [Secondary fetch path broadens network surface] → read-only GET with a
  bearer token, all failures exit 2, and the file path remains the primary
  documented flow (CI-friendly, no token handling).

## Migration Plan

Purely additive: a new subcommand and a new docs page change no existing
behavior, so deployment is the normal release and rollback is a revert.
Existing projects are unaffected until an operator runs the importer;
generated files enter version control through the team's normal review.

## Open Questions

None — flag names, merge strategy, warning format, and runbook steps are
pinned by specs/migration/spec.md.