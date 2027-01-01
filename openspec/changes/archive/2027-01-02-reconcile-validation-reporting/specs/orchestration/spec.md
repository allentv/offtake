# Spec Delta

## MODIFIED Requirements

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
