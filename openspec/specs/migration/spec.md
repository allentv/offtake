# migration Specification

## Purpose

Bring an existing dbt Cloud deployment onto Offtake: map exported dbt Cloud
jobs into a strictly valid `offtake.jobs.yml` with an explicit outcome for
every Cloud attribute, and give operators a runbook that lands artifacts,
environments, and verification on the self-hosted stack.

## Requirements

### Requirement: The importer reads a dbt Cloud jobs export file

The primary input SHALL be dbt Cloud's exported jobs JSON in a file
(`--file`). Output SHALL default to `offtake.jobs.yml` under `--project`,
overridable with `--out`, and `project:` SHALL be the dbt project name from
`dbt_project.yml` (directory-name fallback, as artifact keying uses).
Invalid input — unparseable JSON, a non-object without a `jobs` array, an
empty `jobs` array, or duplicate job names — SHALL exit 2 with nothing
written.

#### Scenario: Valid export produces a jobs file

- **GIVEN** an export file containing one scheduled job named `nightly`
- **WHEN** `offtake import dbt-cloud-jobs --project <dir> --file export.json` runs
- **THEN** `<dir>/offtake.jobs.yml` is written containing that job
- **AND** the command exits 0

#### Scenario: Malformed export is rejected

- **GIVEN** a file that is not valid JSON
- **WHEN** the importer runs against it
- **THEN** the command exits 2 and no output file is written

#### Scenario: Duplicate job names are rejected

- **GIVEN** an export in which two jobs carry the same name
- **WHEN** the importer runs against it
- **THEN** the command exits 2 and no output file is written

### Requirement: Direct fetch from the Cloud API is a secondary input

As an alternative to `--file`, `--cloud-token` together with
`--cloud-project-id` SHALL fetch jobs from the dbt Cloud Public API
(`--cloud-url` overridable) and produce the same mapping, warnings, and
exit codes as the file path. Exactly one input source SHALL be required:
file and token together, or neither, SHALL exit 2. A fetch failure
(authentication, network, API error) SHALL exit 2 with nothing written.

#### Scenario: Token fetch imports like a file does

- **GIVEN** valid Cloud API credentials for a project with jobs
- **WHEN** the importer runs with `--cloud-token` and `--cloud-project-id`
- **THEN** the jobs file is written with the same content a file import of
  those jobs would produce
- **AND** the command exits 0

#### Scenario: Ambiguous or missing input source is rejected

- **GIVEN** the command is invoked with both `--file` and `--cloud-token`,
  or with neither
- **WHEN** the importer runs
- **THEN** the command exits 2 and no output file is written

#### Scenario: Fetch failure is a configuration error

- **GIVEN** the token is invalid or the API is unreachable
- **WHEN** the importer runs
- **THEN** the command exits 2 and no output file is written

### Requirement: Cloud schedules map to the jobspec schedule

`schedule.cron` SHALL map to `jobs[].schedule` when it parses as exactly
five cron fields, expanding standard `@`-shorthand (`@daily` and kin) to its
five-field equivalent, and a `schedule.days` subset SHALL be encoded in the
day-of-week field (absent or full week → `*`).

#### Scenario: Five-field cron is imported verbatim

- **GIVEN** a job with `triggers.schedule: true` and `schedule.cron: "0 3 * * *"`
- **WHEN** the importer runs
- **THEN** the emitted job has `schedule: "0 3 * * *"`

#### Scenario: Cron shorthand is expanded

- **GIVEN** a scheduled job whose `schedule.cron` is `@daily`
- **WHEN** the importer runs
- **THEN** the emitted job has `schedule: "0 0 * * *"`

### Requirement: Jobs without a mappable schedule import as manual-only

Scheduling switched off (`triggers.schedule: false`) SHALL yield a
manual-only job (no `schedule` key) without a warning. An absent or
unparseable cron, and interval or other non-cron schedule types, SHALL
also yield a manual-only job, plus a warning naming the job and the
schedule attribute.

#### Scenario: Disabled scheduling maps to manual-only

- **GIVEN** a job with `triggers.schedule: false`
- **WHEN** the importer runs
- **THEN** the emitted job has no `schedule` key
- **AND** the command exits 0

#### Scenario: Interval schedule warns and stays manual

- **GIVEN** a job whose schedule type is `interval_cron`
- **WHEN** the importer runs
- **THEN** the emitted job has no `schedule` key
- **AND** a warning names the job and the `schedule` attribute

### Requirement: dbt commands map to selection and run flags

Flags SHALL be extracted from the first dbt build/run command in
`execute_steps`: `--select`/`-s` → `jobs[].select`, `--full-refresh` →
`full_refresh: true`, `--target` → `jobs[].target`. An explicit `--target`
flag SHALL win over `settings.target_name`, with a warning when the two
disagree. Each non-dbt (shell/custom) command SHALL produce a warning;
`dbt deps` and `dbt parse` SHALL produce an explicit note; every dbt
build/run command after the first SHALL produce a warning.

#### Scenario: Selection flags are extracted

- **GIVEN** a job whose step runs `dbt build --select tag:daily --full-refresh`
- **WHEN** the importer runs
- **THEN** the emitted job has `select: tag:daily` and `full_refresh: true`

#### Scenario: Custom commands are warned, not dropped silently

- **GIVEN** a job whose step runs `python cleanup.py`
- **WHEN** the importer runs
- **THEN** the emitted job still exists
- **AND** a warning names the job and the unmapped command

#### Scenario: Multiple build commands map the first and warn the rest

- **GIVEN** a job whose steps run `dbt build --select tag:hourly` and then
  `dbt run --select tag:daily`
- **WHEN** the importer runs
- **THEN** the emitted job has `select: tag:hourly`
- **AND** a warning names the second command as not imported

### Requirement: Deferral and docs generation map to spec flags

`run_compare_changes: true` or a set `deferring_job_definition_id` or
`deferring_environment_id` SHALL map to `defer: true`, with a warning that
`compare_changes_flags` is not imported (Offtake CI always builds
`state:modified+`). `generate_docs: true` SHALL map to `docs_refresh: true`.

#### Scenario: State comparison maps to defer

- **GIVEN** a CI job with `run_compare_changes: true`
- **WHEN** the importer runs
- **THEN** the emitted job has `defer: true`
- **AND** a warning names `compare_changes_flags` as not imported

#### Scenario: Docs generation maps to docs_refresh

- **GIVEN** a job with `generate_docs: true`
- **WHEN** the importer runs
- **THEN** the emitted job has `docs_refresh: true`

### Requirement: Prod-targeted jobs import as prod-apply jobs

A job whose target resolves to `prod` SHALL be emitted with `apply: true`
and a warning naming prod-apply semantics. Any `select` on that job SHALL
be omitted with a warning, because apply jobs build `state:modified+` and
do not use a selection.

#### Scenario: Prod job becomes a prod-apply job with warnings

- **GIVEN** a job whose target is `prod` and whose step runs
  `dbt build --select tag:nightly`
- **WHEN** the importer runs
- **THEN** the emitted job has `target: prod` and `apply: true`
- **AND** no `select` key is emitted for that job
- **AND** warnings explain the prod-apply semantics and the dropped select

### Requirement: Every unmappable Cloud attribute yields an explicit warning

Every unmappable Cloud attribute SHALL yield a warning naming the job, the
attribute, and its outcome (unsupported and dropped with a reason, or
skipped). Each attribute SHALL fall in exactly one category: mapped by the
preceding requirements; recognized non-behavioral metadata ignored without
warning; or warned. Warnings SHALL NOT change the exit code — a written
file always exits 0. A job with `state: 2` (deleted) SHALL be skipped with
a warning.

#### Scenario: Known noise attributes each warn

- **GIVEN** a job with `settings.threads: 4` and failure-notification settings
- **WHEN** the importer runs
- **THEN** warnings are emitted naming that job and each of those attributes

#### Scenario: An unrecognized future attribute warns

- **GIVEN** a job carrying an attribute the importer does not know
- **WHEN** the importer runs
- **THEN** a warning names that attribute as unsupported
- **AND** it does not appear in the emitted YAML

#### Scenario: Warnings do not fail the import

- **GIVEN** an export where every job triggers at least one warning
- **WHEN** the importer runs
- **THEN** the jobs file is written and the command exits 0

#### Scenario: Deleted jobs are skipped visibly

- **GIVEN** an export containing a job with `state: 2`
- **WHEN** the importer runs
- **THEN** that job does not appear in the output
- **AND** a warning names it as skipped

### Requirement: Warned and warning-free attribute classes are pinned

The recognized non-behavioral metadata ignored without warning SHALL be
exactly `id`, `account_id`, `project_id`, `job_type`, `dbt_version`, and
timestamps. The warned set SHALL include `settings.threads`, environment
and secret references, notification and execution settings, every
`triggers` entry, `run_lint`, a non-empty `description`, and any attribute
listed in neither class.

#### Scenario: Bookkeeping metadata produces no warnings

- **GIVEN** a job carrying `id`, `account_id`, `project_id`, `job_type`, and `dbt_version`
- **WHEN** the importer runs
- **THEN** no warning names those attributes

### Requirement: Emitted YAML passes strict jobspec validation

The output SHALL validate under `parse_job_spec` — `version: 1`, a
non-empty `project`, and only per-job keys the v1 schema accepts; unknown
keys SHALL never be emitted. Example: input
`{"jobs":[{"name":"nightly","triggers":{"schedule":true},"schedule":{"cron":"0 3 * * *"},"settings":{"target_name":"dev"},"execute_steps":["dbt build --select tag:daily"]}]}`
SHALL produce a job with `name: nightly`, `schedule: "0 3 * * *"`,
`select: tag:daily`, and `target` omitted (the `dev` default).

#### Scenario: The example export yields a valid file

- **GIVEN** an export containing exactly the example job above
- **WHEN** the importer runs
- **THEN** `parse_job_spec` accepts the emitted file
- **AND** the emitted job carries only `name`, `schedule`, and `select`

#### Scenario: Cloud-only attributes never become keys

- **GIVEN** jobs carrying `settings.threads`, notifications, and webhook fields
- **WHEN** the importer runs
- **THEN** every emitted job object contains only keys the v1 schema accepts
- **AND** those Cloud attributes appear solely as warnings

### Requirement: An existing output file is refused without --force

If the output path already exists, the importer SHALL refuse to write,
print a warning naming that path, and exit 2 leaving the file untouched —
unless `--force` is given, in which case the merge in the next requirement
applies. An existing output file that does not itself pass jobspec
validation SHALL also exit 2, unchanged.

#### Scenario: Existing file without --force refuses

- **GIVEN** `offtake.jobs.yml` already exists at the output path
- **WHEN** the importer runs without `--force`
- **THEN** the file is byte-for-byte unchanged
- **AND** the command exits 2 with a warning naming the path

#### Scenario: --force proceeds with the merge

- **GIVEN** `offtake.jobs.yml` already exists at the output path
- **WHEN** the importer runs with `--force`
- **THEN** the import completes and exits 0

### Requirement: Re-running the importer merges deterministically

With `--force` on an existing valid file, `version` and `project` SHALL be
preserved from that file; imported jobs SHALL be upserted by `name`
(existing entries replaced in place, new ones appended in input order); and
jobs absent from the input SHALL be preserved. Serialization SHALL be
stable, so re-running against the same input yields a byte-identical file.

#### Scenario: Re-running the same input is a no-op

- **GIVEN** a successful `--force` import of an unchanged export
- **WHEN** the importer runs again with the same input
- **THEN** the output file is byte-identical to the first run

#### Scenario: Manually authored jobs survive an import

- **GIVEN** an existing file containing a hand-written job `local-check`
- **WHEN** `--force` imports an export without that job
- **THEN** `local-check` remains in the file unchanged
- **AND** imported jobs from the export are present alongside it

### Requirement: The runbook imports artifacts via seed-state

A migration runbook SHALL document the dbt Cloud Artifacts API download of
`manifest.json` feeding the existing `offtake artifacts seed-state --project
<dir> --file ...` step, as the way to make prod state comparison available
before any Offtake run exists.

#### Scenario: Seeded artifacts enable state comparison

- **GIVEN** an operator follows the runbook's artifact step with a manifest
  downloaded from the Cloud Artifacts API
- **WHEN** `offtake artifacts seed-state` completes
- **THEN** the next `offtake ci build` performs a state comparison against
  the seeded prod manifest

### Requirement: The runbook covers environments, secrets, and verification

The migration runbook SHALL state that dbt Cloud environments and secrets
are manual migration steps (the importer warns; their automation is
post-MVP), SHALL assign CI trigger wiring to the CI vendor (no webhook or
CI-config import), and SHALL end with verification: `offtake ci build`
state comparison against the seeded prod manifest before Cloud is
decommissioned.

#### Scenario: Manual steps are enumerated

- **GIVEN** an operator follows the runbook after the job import
- **WHEN** they reach the environments and secrets section
- **THEN** it lists each manual step and explains why the importer warned
  about it

#### Scenario: Verification gates decommissioning

- **GIVEN** jobs are imported, artifacts seeded, and environments configured
- **WHEN** the operator runs `offtake ci build`
- **THEN** the build defers to the seeded prod state
- **AND** the runbook marks Cloud decommissioning safe only after this passes
