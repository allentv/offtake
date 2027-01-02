# Spec Delta

## MODIFIED Requirements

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
