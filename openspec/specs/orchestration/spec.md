# orchestration Specification

## Purpose

Turn validated job specs into a working scheduling loop: jobs deploy to the orchestrator, run on schedule or on demand, expose run status and history, retry failures, and run post-run hooks.

## Requirements

### Requirement: Job specs validate before deployment

The system SHALL reject an invalid job spec before changing any orchestrator state, reporting every problem found (unknown keys, duplicate job names, malformed cron, missing required fields).

#### Scenario: Invalid spec blocks deployment

- **WHEN** a job spec containing a duplicate job name is validated for deployment
- **THEN** validation fails with the duplicate named in the error
- AND no orchestrator state changes

#### Scenario: Valid spec validates cleanly

- **WHEN** a well-formed job spec is validated for deployment
- **THEN** validation succeeds with no errors

#### Scenario: Every violation is reported together

- **GIVEN** a job spec that breaks more than one validation rule across
  different jobs
- **WHEN** the spec is validated for deployment
- **THEN** validation reports every violation, ordered by the field path
  that produced each one
- AND each reported problem names its own offending field path

### Requirement: Deploying job specs is idempotent

The system SHALL make the orchestrator's schedules match the deployed job specs, and repeated or incremental deployments SHALL NOT create duplicate schedules.

#### Scenario: Repeated deploy creates no duplicates

- **WHEN** the same job spec is deployed twice
- **THEN** the orchestrator contains exactly one schedule per job in the spec

#### Scenario: Removed job disappears after deploy

- **WHEN** a job is removed from the spec and the spec is redeployed
- **THEN** the orchestrator no longer contains a schedule for the removed job

### Requirement: Manual trigger runs a job on demand

The system SHALL start a run of a named job on demand, executing dbt with that job's selection, target, and full-refresh settings, and SHALL return a run identifier to the caller.

#### Scenario: Trigger starts the job's dbt command

- **WHEN** a job named `nightly` with selection `tag:daily` is triggered manually
- **THEN** a run starts that executes dbt with selection `tag:daily` against the job's target
- AND a run identifier is returned to the caller

### Requirement: Scheduled jobs run without intervention

The system SHALL start a run of each scheduled job at its configured cron times, using the job's configured dbt arguments.

#### Scenario: Cron time reached

- **WHEN** a job scheduled at `0 3 * * *` reaches its scheduled time
- **THEN** a run of that job starts with the job's configured arguments

### Requirement: Run status and history are observable

The system SHALL report a run's state as queued, running, success, or failed, and the orchestrator SHALL retain history of past runs.

#### Scenario: Status of a finished run

- **WHEN** the status of a run whose dbt build passed is queried
- **THEN** the reported state is `success`

#### Scenario: Failed run visible in history

- **WHEN** a scheduled run exits non-zero
- **THEN** the orchestrator's run history shows that run as `failed`

### Requirement: Failed runs are retried

The system SHALL retry a failed run at least once by default, and the retry count SHALL be configurable per deployment without editing job specs.

#### Scenario: Transient failure recovers on retry

- **WHEN** a run fails and default retry settings are in effect
- **THEN** the orchestrator starts a second attempt of that run

### Requirement: Successful runs can refresh the docs site

The system SHALL regenerate the documentation site after a run of a job whose
spec opts in (`docs_refresh`) and SHALL publish the regenerated site to the
location the stack serves at `/docs/`, and SHALL NOT regenerate or publish it
when that run fails.

#### Scenario: Docs refresh after opted-in success

- **WHEN** a run of a job with `docs_refresh` enabled completes successfully
- **THEN** the docs site is regenerated from the project's current state
- AND the site served at `/docs/` reflects the regenerated content

#### Scenario: Fresh stack first opted-in run

- **WHEN** a fresh stack whose docs directory has never been populated
  completes its first successful run of a job with `docs_refresh` enabled
- **THEN** `/docs/` serves the project's models, lineage graph, and test
  results without any manual copy step beyond the documented bootstrap

#### Scenario: No refresh on failure

- **WHEN** a run of a job with `docs_refresh` enabled fails
- **THEN** the docs site is not regenerated
- AND the previously served site remains unchanged

### Requirement: The stack provides a working scheduling loop after startup

`docker compose up` SHALL yield a stack in which a job spec's job is visible in the orchestrator, manually triggerable, and its run history observable, with no manual fix-up beyond the documented one-time object-store bootstrap.

#### Scenario: Fresh checkout to first run

- **WHEN** a fresh checkout is started with `docker compose up` plus the documented bootstrap command
- **THEN** the sample project's scheduled job appears in the orchestrator
- AND manually triggering it completes a dbt run with observable history

### Requirement: Job specs validate through the control-plane API

The system SHALL expose `POST /api/jobs/validate`, accepting a JSON body
`{"yaml": "<string>"}` and running the same validation used before
deployment on the submitted text. On success it SHALL respond 200 with a
structured summary of the parsed spec; on failure it SHALL respond 400 with
the standard error envelope (`{"error": {"code", "message"}}`) extended
with error context. The endpoint SHALL have no side effects: no repository
writes, no orchestrator changes.

#### Scenario: Valid spec returns a structured summary

- **GIVEN** a submitted YAML string that parses as a valid version-1 job spec
- **WHEN** it is posted to `POST /api/jobs/validate`
- **THEN** the response is 200 with `valid: true`, the spec's `version` and
  `project`, and one summary entry per job naming its `name`, `schedule`,
  `target`, and `apply` flag

#### Scenario: Rule violation returns a field-level error envelope

- **GIVEN** a submitted YAML string that is well-formed but breaks a
  validation rule (for example a job targeting `prod` without `apply: true`)
- **WHEN** it is posted to `POST /api/jobs/validate`
- **THEN** the response is 400 with error code `invalid_job_spec` with a
  message naming one of the problems and its field path (for example
  `jobs[0].target`)
- AND the envelope carries every problem found as an ordered list whose
  entries each give a human-readable message and the path of the offending
  field

#### Scenario: Several violations are reported in one response

- **GIVEN** a submitted YAML string that is well-formed but breaks several
  validation rules across different jobs (for example one job targeting
  `prod` without `apply: true` and another with an unknown key)
- **WHEN** it is posted to `POST /api/jobs/validate`
- **THEN** the response is 400 with error code `invalid_job_spec`
- AND the problem list contains every violation, ordered by field path
  (for example `jobs[0].target` then `jobs[1]`)

#### Scenario: Single violation still identifies its field

- **GIVEN** a submitted YAML string that breaks exactly one validation rule
- **WHEN** it is posted to `POST /api/jobs/validate`
- **THEN** the response is 400 with error code `invalid_job_spec` and a
  problem list of exactly one entry naming that field

#### Scenario: Malformed YAML reports its position

- **WHEN** a submitted string is not valid YAML
- **THEN** the response is 400 with error code `invalid_yaml`, a message
  describing the syntax problem, and the 1-based line and column where
  parsing failed

#### Scenario: Missing or non-string input is rejected

- **WHEN** the request body is not JSON, or lacks a string `yaml` field
- **THEN** the response is 400 with error code `invalid_request`

#### Scenario: Validation writes nothing

- **WHEN** any payload is posted to `POST /api/jobs/validate`
- **THEN** no file in the repository is created or modified and no
  orchestrator state changes

### Requirement: Job-spec validation errors carry field and position context

The system SHALL attach to every job-spec validation failure the path of the
field that failed, in addition to the existing human-readable message,
without changing validation strictness or the CLI exit-code contract (2 for
configuration errors). YAML syntax failures SHALL additionally carry the
1-based line and column where parsing failed.

#### Scenario: Semantic error names the offending field

- **WHEN** a job spec fails validation because `jobs[0].schedule` is not a
  5-field cron expression
- **THEN** the raised error carries both the human-readable message and the
  field path `jobs[0].schedule`

#### Scenario: CLI exit codes are unchanged

- **WHEN** the CLI validates a job spec that fails a validation rule
- **THEN** the process exits with code 2 and prints the human-readable
  message naming the offending job or field

#### Scenario: All violations are reported, not only the first

- **WHEN** a job spec violates more than one validation rule
- **THEN** validation reports every violation in field order, each with its
  own message and field path — matching what deploy-time validation reports

#### Scenario: Fail-fast reporting is preserved

- **WHEN** a job spec is not a mapping, declares an unsupported `version`,
  or has an absent or non-list `jobs` key
- **THEN** validation reports only that structural error and stops, because
  no per-job problems can be evaluated

#### Scenario: YAML syntax errors include position

- **WHEN** a job spec cannot be parsed as YAML
- **THEN** the raised error carries the 1-based line and column reported by
  the YAML parser alongside the message

### Requirement: Job templates are served for scaffolding

The system SHALL expose `GET /api/jobs/templates` returning one YAML snippet
per preset — `nightly`, `manual`, and `apply` — each conforming to job-spec
`version: 1` with its fields and defaults drawn from the implemented schema.
The optional `preset` query parameter SHALL narrow the response to that one
preset, an unknown preset SHALL return the standard 404 error envelope, and
the endpoint SHALL neither read nor write the repository's job file.

#### Scenario: All presets are available by default

- **WHEN** `GET /api/jobs/templates` is requested without a query parameter
- **THEN** the response contains the `nightly`, `manual`, and `apply`
  templates

#### Scenario: Preset filter narrows the response

- **WHEN** `GET /api/jobs/templates?preset=nightly` is requested
- **THEN** the response contains only the `nightly` template, and that
  template includes a 5-field cron schedule with no `apply` or `prod`
  settings

#### Scenario: Apply preset is a valid apply job

- **WHEN** `GET /api/jobs/templates?preset=apply` is requested
- **THEN** the response contains only the `apply` template, and that
  template sets `target: prod` and `apply: true`

#### Scenario: Returned templates pass validation

- **WHEN** any returned template is posted to `POST /api/jobs/validate`
- **THEN** validation succeeds with `valid: true`

#### Scenario: Unknown preset is rejected

- **WHEN** `GET /api/jobs/templates?preset=bogus` is requested
- **THEN** the response is a 404 standard error envelope naming the unknown
  preset

### Requirement: The New job screen validates as the user edits

The control-plane UI SHALL provide a New job screen at `/jobs/new`, nested
under the existing Orchestration → Jobs breadcrumb hierarchy and reachable
from the Jobs list. The screen SHALL offer preset selection and job fields
and SHALL validate the current generated YAML through the validate
endpoint as the user edits, showing the validation result inline without
leaving the screen.

#### Scenario: Reachable from the Jobs list

- **WHEN** the user selects the New job action on the Jobs list
- **THEN** the `/jobs/new` screen renders as a form with a preset picker
  and the breadcrumb reads Orchestration → Jobs → New job

#### Scenario: Edits are validated live

- **WHEN** the user changes a field so the generated YAML becomes invalid
- **THEN** the screen shows the validation error message and the offending
  field inline, without leaving the screen or reloading

#### Scenario: Deep link opens the screen

- **WHEN** a browser URL pointing directly at `/jobs/new` is loaded
- **THEN** the New job screen renders with the navigation and breadcrumb
  intact

### Requirement: The scaffold flow ends at copy, never a server write

Once the generated YAML validates, the screen SHALL display the complete
YAML with a copy affordance, and SHALL offer no control that writes to the
server, edits an existing job, or configures scheduling — the flow ends at
copying the YAML into the repository for a reviewed PR.

#### Scenario: Valid YAML is emitted for copy

- **WHEN** the generated YAML passes validation
- **THEN** the screen displays the complete YAML with a copy control, and
  offers no save-to-server, edit, or delete action for any job
