# Spec Delta

## Purpose

Let analytics engineers understand scheduling health and debug runs from the
browser — jobs list, job detail, project run history, and run detail with
steps, logs, and per-node results — mirroring dbt Cloud's monitoring screens.

## ADDED Requirements

### Requirement: Jobs list shows schedule and last verdict at a glance

The Jobs list SHALL show, for every job in the deployed job spec: name,
schedule (or "Manual only"), the environment, the status of its most recent
run, and next scheduled run time where applicable, without requiring the
user to open the job.

#### Scenario: Sample job visible after startup

- **WHEN** the stack is running with the sample project deployed
- **THEN** the nightly job appears with its cron schedule and last-run
  status on the list

#### Scenario: Manual-only job labeled correctly

- **WHEN** a job spec entry has no schedule
- **THEN** the Jobs list shows it as manual-only with no next-run time

### Requirement: A job can be triggered from the UI

The Jobs list and job detail screen SHALL offer a run-now action that starts
a run of that job through the orchestrator and reflects the new run in the
job's history.

#### Scenario: Run now starts a run

- **WHEN** the user activates run-now on the nightly job
- **THEN** the orchestrator starts a run of that job
- AND a new run identifier appears in the job's run history in a
  Queued/Running state

### Requirement: Job detail presents history and configuration

The job detail screen SHALL show an overview of recent runs (status,
trigger cause, start time, duration) newest first, and a read-only view of
the job's configuration — schedule, dbt selection/target/full-refresh
arguments, the `apply` marker, freshness and docs-refresh opt-ins —
matching the job spec.

#### Scenario: Configuration matches the spec file

- **WHEN** a job with `freshness: true` is opened
- **THEN** the detail screen shows freshness as enabled
- AND the displayed schedule and dbt arguments equal those in
  `offtake.jobs.yml`

#### Scenario: Apply job is identifiable

- **WHEN** a job declared `apply: true` (target prod) is opened
- **THEN** the configuration section shows it as an apply job

### Requirement: Run history lists project runs with provenance

A project-wide run history screen SHALL list runs across all jobs with job
name, status chip, trigger cause (scheduled or manual), start time, and
duration, filterable by job and status, sourced from the orchestrator's
retained history.

#### Scenario: Failed scheduled run visible

- **WHEN** a scheduled run exits non-zero
- **THEN** run history shows that run with an Error status chip
- AND filtering by that job narrows to its runs only

### Requirement: Run detail exposes steps, logs, and node results

The run detail screen SHALL show: a status header (state, timings, rerun
action), the run's steps in order each with its own state and duration, a
log viewer for the selected step, and a per-node results table parsed from
the run's artifacts with outcomes (at minimum Success, Failure, Warning,
Skipped) and the failure reason for failed nodes. Links to the run's
artifacts (manifest, run_results) SHALL be available from the screen.

#### Scenario: dbt test failure is diagnosable in place

- **WHEN** a run fails because a dbt data test failed
- **THEN** run detail shows the step as Error
- AND the results table identifies the failing test node with its failure
  reason
- AND that node's logs are viewable from the step's log viewer

#### Scenario: Successful run shows all-green steps

- **WHEN** a run completes successfully
- **THEN** every step in the timeline shows Success
- AND the results table contains no Failure outcomes

### Requirement: Rerun from the UI

The run detail screen SHALL offer a rerun action that starts a new run of
the same job through the orchestrator and links the user to the resulting
new run.

#### Scenario: Rerun after failure

- **WHEN** the user activates rerun on a failed run
- **THEN** a new run of that job is started
- AND the UI shows the new run's identifier and state
