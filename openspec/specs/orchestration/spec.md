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
