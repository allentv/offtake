# Spec Delta

## ADDED Requirements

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
- **THEN** the response is 400 with error code `invalid_job_spec`, a message
  naming the problem, and the path of the offending field (for example
  `jobs[0].target`)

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

#### Scenario: Fail-fast reporting is preserved

- **WHEN** a job spec violates more than one validation rule
- **THEN** validation reports only the first violation in field order,
  exactly as deploy-time validation does today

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