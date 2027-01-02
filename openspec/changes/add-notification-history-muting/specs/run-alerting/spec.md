# Spec Delta

## ADDED Requirements

### Requirement: Per-job channel routing

A notification SHALL be delivered to the job's routing override when one is set, otherwise to every configured channel; the resolved set SHALL be intersected with the channels currently configured. Overrides SHALL be set per job from the Notification settings screen and persisted so they survive a restart.

#### Scenario: Default routing is unchanged

- **WHEN** a run of a job with no routing override fails
- **THEN** every configured channel receives the notification

#### Scenario: Override routes elsewhere

- **GIVEN** the Slack and email channels are configured and a job's override selects email only
- **WHEN** a run of that job fails
- **THEN** email receives the notification
- **AND** Slack receives nothing for that run

#### Scenario: Override names only unconfigured channels

- **GIVEN** a job's override selects only a channel that is not configured
- **WHEN** a run of that job fails
- **THEN** nothing is sent
- **AND** a warning that alerting is unconfigured is logged
- **AND** the run outcome is recorded normally

#### Scenario: Override survives a restart

- **GIVEN** a per-job routing override has been saved
- **WHEN** the control plane restarts
- **THEN** the next notification for that job still resolves by the override

### Requirement: Muting suppresses delivery, never recording

While a mute is active — globally or for one job — the system SHALL NOT transmit run-triggered notifications for the covered jobs, SHALL still record each suppressed notification in history, and SHALL leave run execution and run outcomes untouched. Every mute SHALL carry an expiry timestamp, be rejected if it lacks one or exceeds the documented maximum window, and be inert once expired.

#### Scenario: Global mute silences every job

- **GIVEN** a global mute with a future expiry
- **WHEN** a run of any job fails
- **THEN** no notification is transmitted
- **AND** the run executes and records its outcome normally

#### Scenario: Job mute covers only that job

- **GIVEN** a mute is active for job A
- **WHEN** a run of job B fails
- **THEN** job B's notification is delivered to its resolved channels

#### Scenario: Suppressed notifications are recorded

- **GIVEN** a mute is active
- **WHEN** a run fails
- **THEN** history records the notification for that job and run with a suppressed outcome

#### Scenario: Mute without expiry is rejected

- **WHEN** a mute is requested without an expiry timestamp or with an expiry beyond the documented maximum window
- **THEN** the standard error envelope is returned
- **AND** no mute is stored

#### Scenario: Expired mute delivers again

- **GIVEN** a mute whose expiry has passed
- **WHEN** a run fails
- **THEN** the notification is delivered to its resolved channels

#### Scenario: Active mute survives a restart

- **GIVEN** a mute with a future expiry
- **WHEN** the control plane restarts
- **THEN** suppression still applies until the expiry passes

#### Scenario: Test sends ignore mutes

- **GIVEN** a mute is active
- **WHEN** an operator requests a test notification
- **THEN** every configured channel receives the test message

### Requirement: Notification history is durable and queryable

Every run-originated notification attempt — failed-run and freshness notifications plus test sends — SHALL be recorded durably: timestamp, level, job, run identifier or test origin, channel, and delivery outcome including send-failure reasons and suppression, never secrets, in the artifact store root, queryable through an API filtered by job, run, channel, level, and outcome with bounded retention. A history write failure SHALL be logged and SHALL NOT block or alter delivery.

#### Scenario: Delivered notification recorded

- **WHEN** a run fails and a configured channel delivers the notification
- **THEN** history contains a record naming the job, the run identifier, the channel, the level, and a sent outcome

#### Scenario: Send failure recorded without changing the run

- **GIVEN** a configured channel rejects a notification
- **WHEN** the send fails
- **THEN** history records a failed outcome for that channel with the failure reason
- **AND** the run outcome is unchanged

#### Scenario: Unconfigured attempt recorded

- **WHEN** a run fails with no channel configured
- **THEN** history records the attempt with an unconfigured outcome
- **AND** the unconfigured warning is still logged

#### Scenario: Test send recorded

- **WHEN** an operator sends a test notification
- **THEN** history records it with a test origin and its per-channel outcomes

#### Scenario: Query filters newest first

- **GIVEN** history holds records for several jobs and channels
- **WHEN** the history API is queried with a job filter
- **THEN** only that job's records are returned, newest first, within a bounded page

#### Scenario: Retention bounds history growth

- **GIVEN** history holds records older than the retention window
- **WHEN** the retention sweep runs
- **THEN** only records within the window remain

#### Scenario: History outage never blocks alerting

- **WHEN** the history store cannot be written at notification time
- **THEN** the notification is still delivered
- **AND** the write failure is logged as a warning

### Requirement: Control-plane alert deliveries stay out of the run-notification history

The run-notification history SHALL NOT record control-plane health alerts: `add-control-plane-alert-delivery` delivers, logs, and tracks those alerts itself.

#### Scenario: A control-plane alert leaves no history record

- **WHEN** a control-plane health alert is delivered through a configured channel
- **THEN** the run-notification history gains no record for it, while run-originated and test records continue to be written

### Requirement: Notification operations are visible in the UI

The Notification settings screen SHALL show per-job routing overrides and allow changing them, SHALL show active mutes with their remaining time and allow ending one early, and SHALL show recent notification history with filters for job, channel, and outcome — never displaying secrets.

#### Scenario: Routing configured from the screen

- **WHEN** an operator changes a job's routing on the Notification settings screen
- **THEN** the change is saved
- **AND** the next notification for that job resolves by the new override

#### Scenario: Active mute is visible with expiry

- **GIVEN** a global or per-job mute is active
- **WHEN** the Notification settings screen is opened
- **THEN** the mute is listed with its scope and remaining time
- **AND** a control to end it early is offered

#### Scenario: History empty state

- **WHEN** the screen is opened with no notification ever attempted
- **THEN** the history section shows an empty state, not an error
