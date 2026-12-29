# run-alerting Specification

## Purpose

Notify configured channels when runs fail or freshness thresholds are violated, so data incidents surface without anyone watching the orchestrator.

## Requirements

### Requirement: Failed runs send notifications

The system SHALL send a notification for every failed run — including runs failing because a dbt data test failed — containing the job name, the run identifier, and the outcome.

#### Scenario: dbt test failure alerts

- **WHEN** a run fails because a dbt data test failed
- **THEN** a notification naming the job and run is sent to each configured channel

#### Scenario: Successful run stays silent

- **WHEN** a run completes successfully
- **THEN** no failure notification is sent

### Requirement: Channels are configured by environment

The system SHALL route notifications to a Slack webhook and/or SMTP email based on environment configuration. With no channels configured, runs SHALL still execute normally and the system SHALL log a warning that alerting is unconfigured.

#### Scenario: Slack webhook configured

- **WHEN** the Slack webhook environment variable is set and a run fails
- **THEN** a message describing that run is delivered to the webhook

#### Scenario: No channels configured

- **WHEN** no notification channels are configured and a run fails
- **THEN** the run outcome is still recorded normally
- AND a warning that alerting is unconfigured is logged

### Requirement: Freshness violations notify through the same channels

The system SHALL send a warning-level notification for a warning-level freshness breach and a failure notification for an error-level freshness breach, using the configured channels.

#### Scenario: Warning-level staleness

- **WHEN** a freshness check reports data older than its warning threshold but within its error threshold
- **THEN** a warning notification is sent through each configured channel
- AND the run is not marked failed

#### Scenario: Error-level staleness

- **WHEN** a freshness check reports data older than its error threshold
- **THEN** a failure notification is sent through each configured channel
- AND the run is marked failed
