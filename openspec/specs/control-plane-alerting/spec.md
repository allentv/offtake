# control-plane-alerting Specification

## Purpose

Deliver the control-plane operational signals that
`control-plane-observability` classifies as alert-worthy to the
notification channels the operator already has configured, with
anti-flapping triggers, a defined message contract, and best-effort delivery
that can never take down the control plane.

## Requirements

### Requirement: Control-plane alert-worthy signals are delivered

The system SHALL send a notification for each control-plane signal that the
control-plane-observability capability classifies as alert-worthy — failed
dependency readiness checks, `store_unavailable` responses, approvals
pending beyond the configured age threshold, audit write failures, and
develop execution timeouts — and SHALL NOT notify for signals classified
informational.

#### Scenario: Alert-worthy signal delivered

- **WHEN** a classified alert-worthy signal enters its fired state
- **THEN** a notification naming that signal is sent to each configured
  channel

#### Scenario: Informational signals never notify

- **WHEN** only informational metrics change, such as request counts, login
  throttle trips, or develop in-flight usage
- **THEN** no notification is sent

### Requirement: Delivery reuses the run-alerting channels

Control-plane notifications SHALL route through the same channels configured
for run alerting — the Slack webhook environment variable and the SMTP
settings with the alert recipient — detected by the same presence-only
channel check, with email delivered directly over SMTP because no run exists
to hang the message on. With no channel configured the system SHALL log one
warning that alerting is unconfigured and send nothing.

#### Scenario: Slack webhook receives control-plane alerts

- **WHEN** the Slack webhook is configured and a control-plane alert fires
- **THEN** a message naming the signal is delivered to the webhook

#### Scenario: Email-only setup delivers without a run

- **WHEN** only SMTP is configured and a control-plane alert fires
- **THEN** the email is delivered over the configured SMTP settings without
  any DAG or run being involved

#### Scenario: No channels configured stays silent

- **WHEN** no channel is configured and a control-plane alert condition
  fires
- **THEN** one warning that alerting is unconfigured is logged
- **AND** nothing is sent and control-plane requests are unaffected

### Requirement: Delivery triggers are sustained, deduplicated, and reversible

The system SHALL evaluate alert-worthy signals on a fixed interval and SHALL
fire only when a failure persists for a configured number of consecutive
evaluations (default 3) or reaches a configured burst count (default 5)
within one interval, so a condition that recovers inside the window sends
nothing. While the condition persists no duplicates are sent; on recovery
one resolution notification is sent and the signal re-arms.

#### Scenario: Flapping dependency stays silent

- **WHEN** a dependency check fails for fewer consecutive evaluations than
  the configured window and then recovers
- **THEN** no notification is sent

#### Scenario: Sustained failure alerts once

- **WHEN** an alert-worthy condition persists across the full evaluation
  window
- **THEN** exactly one alert notification is sent
- **AND** continued evaluation of the same ongoing condition sends nothing
  further

#### Scenario: Burst bypasses the window

- **WHEN** a signal's event count reaches the burst threshold within a
  single evaluation interval
- **THEN** an alert notification is sent without waiting for the window to
  elapse

#### Scenario: Recovery resolves and re-arms

- **WHEN** a previously fired signal passes its next evaluation
- **THEN** one resolution notification is sent
- **AND** the signal is able to fire again if the condition returns

### Requirement: Notifications carry the signal and its evidence

Each control-plane notification SHALL identify the signal by name, state its
alert level, include the observed value and the threshold or window
breached, note when the condition first began, and point to the readiness
and metrics endpoints. Messages SHALL NOT contain channel secrets or
unbounded data such as raw request paths or credentials.

#### Scenario: Approval-age alert carries its evidence

- **WHEN** the oldest pending approval has exceeded the configured age
  threshold and the alert fires
- **THEN** the message names the approval-age signal, the configured
  threshold, the observed age, and when the condition began
- **AND** the message points to the readiness and metrics endpoints

#### Scenario: No secrets in any message

- **WHEN** a control-plane notification is sent to either channel
- **THEN** no webhook URL, SMTP password, or session token appears in the
  message

### Requirement: Delivery failure never affects the control plane

The system SHALL catch every notification send failure, log it as a
warning, and never raise into request handling, readiness, metrics, or
startup; each send SHALL be bounded by the existing 10-second request
timeout. An undelivered alert SHALL be retried on the next evaluation while
the condition persists, and no duplicate SHALL be sent once a delivery
succeeds.

#### Scenario: Webhook outage does not take down the API

- **WHEN** the configured webhook rejects or times out while an alert is
  being sent
- **THEN** the failure is logged as a warning
- **AND** control-plane requests continue to be served normally

#### Scenario: Failed send retried until delivered once

- **WHEN** a send fails and the condition is still failing on the next
  evaluation
- **THEN** the send is retried
- **AND** once one delivery succeeds, no further duplicate for that
  condition is sent
