# Spec Delta

## ADDED Requirements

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
