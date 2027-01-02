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

### Requirement: Notification configuration is visible in the UI

The control-plane UI SHALL offer a Notification settings screen showing, for
each channel (Slack webhook, SMTP email), whether it is configured — never
displaying channel secrets — SHALL flag an unconfigured setup explicitly,
and SHALL state which run events notify.

#### Scenario: Channels configured

- **WHEN** the Notification settings screen is opened while both channels
  are configured
- **THEN** each channel reports as configured
- AND no unconfigured warning is shown

#### Scenario: Unconfigured setup flagged

- **WHEN** the screen is opened with no channel configured
- **THEN** a banner states that failed runs will be silent until a channel
  is configured
- AND no secret value (webhook URL, password) appears anywhere on the screen

#### Scenario: What fires is stated

- **WHEN** the screen is displayed
- **THEN** it states that final-attempt run failures notify and freshness
  breaches notify at warn/error level

#### Scenario: Control-plane alerts stated

- **WHEN** the screen is displayed
- **THEN** it also states that control-plane health alerts notify through
  these channels

#### Scenario: Unconfigured setup flags control-plane silence

- **WHEN** the screen is opened with no channel configured
- **THEN** the unconfigured banner also states that control-plane health
  alerts will be silent

### Requirement: Operators can send a test notification

The system SHALL provide a test-notification action that sends a message
through every configured channel and reports the per-channel delivery
outcome to the caller; with no channels configured it SHALL fail with the
standard error envelope and send nothing.

#### Scenario: Test delivered

- **WHEN** a test notification is requested with the Slack channel configured
- **THEN** the response reports success for that channel
- AND a test message arrives at the webhook

#### Scenario: Unconfigured rejected

- **WHEN** a test notification is requested with no channels configured
- **THEN** the standard error envelope is returned
- AND nothing is sent

#### Scenario: Channel failure is reported, not swallowed

- **WHEN** a configured channel rejects the test message
- **THEN** the response reports that channel's failure
- AND the remaining configured channels still receive the message
