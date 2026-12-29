# data-freshness Specification

## Purpose

Let jobs opt into freshness checking so stale upstream data is detected on schedule and reflected in the run outcome.

## Requirements

### Requirement: Freshness is opt-in per job

A job spec field SHALL enable freshness checking for that job. Jobs without the field SHALL NOT execute freshness checks.

#### Scenario: Opted-in job runs freshness

- **WHEN** a run of a job with freshness enabled completes its dbt build successfully
- **THEN** a freshness check runs as part of the same job run

#### Scenario: Non-opted-in job skips freshness

- **WHEN** a run of a job without the freshness field executes
- **THEN** no freshness check is executed

### Requirement: Thresholds decide the run outcome

The system SHALL honor the freshness thresholds configured in the dbt project: an error-level breach SHALL mark the run failed, and results within thresholds SHALL leave the run successful.

#### Scenario: Error threshold breached

- **WHEN** freshness results exceed an error threshold configured in the dbt project
- **THEN** the job run is marked failed

#### Scenario: All results within thresholds

- **WHEN** all freshness results are within their configured thresholds
- **THEN** the job run is marked successful

#### Scenario: Warning threshold breached only

- **WHEN** freshness results exceed a warning threshold but not an error threshold
- **THEN** the job run is marked successful
