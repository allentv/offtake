# ci/events Specification

## Purpose

Give CI systems one vendor-neutral, signed HTTP contract for reporting PR
lifecycle (open/push/close) to the stack, so merge-close schema cleanup is
automatic and PR events become durable state for run attribution and audit.

(Non-normative ownership note: *which* CI systems can call this contract and
how they wire it — the capability matrix, the nightly-sweep fallback, and
the conforming-wrapper checklist — belongs to the CI runner-topology
capability `ci/runner-topology`; this capability defines only the wire
contract, the stored events, and the cleanup dispatch.)

## Requirements

### Requirement: Signed event endpoint accepts a versioned JSON envelope

The control-plane JSON API SHALL expose `POST /api/events`, accepting a JSON
envelope `{v, type, id, occurred_at, payload}` validated against the
committed JSON Schema for the envelope. Any other method on that path SHALL
fail with the uniform error envelope and `method_not_allowed`. The payload of
every event type SHALL carry the PR number, branch, commit, and project; a
`pr.closed` payload SHALL additionally carry a boolean `merged`.

#### Scenario: Valid envelope accepted

- **GIVEN** a delivery passes signature verification and matches the envelope
  schema with `v: 1` and a known `type`
- **WHEN** it is posted to `POST /api/events`
- **THEN** the response is HTTP 200 carrying the event's `id` and
  `duplicate: false`

#### Scenario: Wrong method rejected

- **WHEN** a GET (or any non-POST) request is made to `/api/events`
- **THEN** the response is the uniform error envelope with code
  `method_not_allowed`

#### Scenario: Non-JSON content rejected

- **WHEN** a delivery arrives without `Content-Type: application/json`
- **THEN** the response is the uniform error envelope with code
  `unsupported_media_type` and no event is recorded

### Requirement: Event deliveries are authenticated by an HMAC signature

The endpoint SHALL authenticate each delivery with an HMAC-SHA256 signature
header (`sha256=<hex>`) computed over `"<timestamp>.<raw request body>"`,
where `<timestamp>` arrives in a dedicated timestamp header as Unix seconds.
The signature and timestamp SHALL be verified before the body is parsed, and
a timestamp more than 300 seconds from server time SHALL be rejected as
stale.

#### Scenario: Correct signature accepted

- **GIVEN** the deployment has a secret configured and the sender signs
  `"<timestamp>.<body>"` with it
- **WHEN** the delivery arrives within the timestamp window
- **THEN** signature verification passes and processing continues

#### Scenario: Missing or wrong signature rejected

- **WHEN** a delivery arrives with a missing signature header, a wrong
  timestamp header, or a signature computed with any other secret
- **THEN** the response is the uniform error envelope with code
  `invalid_signature` and no event is recorded

#### Scenario: Stale timestamp rejected

- **WHEN** a correctly signed delivery carries a timestamp more than 300
  seconds from server time
- **THEN** the response is the uniform error envelope with code
  `stale_timestamp` and no event is recorded

### Requirement: The endpoint uses one deployment-wide secret, with no per-vendor configuration

There SHALL be exactly one event secret per deployment
(`OFFTAKE_EVENTS_SECRET`), distributed to each CI system's own secret store
(webhook-secret scheme). The server SHALL NOT know, match, or configure which
CI vendor sends events — no adapter registry and no per-vendor configuration
surface. When no secret is configured the endpoint SHALL fail closed.

#### Scenario: Fail closed without a secret

- **WHEN** a delivery arrives while no event secret is configured
- **THEN** the response is the uniform error envelope with code
  `events_disabled` and no event is recorded

#### Scenario: One secret serves every sender

- **GIVEN** two different CI systems are configured with the same
  per-project secret
- **WHEN** each posts a correctly signed delivery
- **THEN** both are accepted, with no server-side knowledge of either vendor

### Requirement: Unknown event types are rejected

The endpoint SHALL reject a delivery whose `type` is not one of the defined
event types with the uniform error envelope and code `unknown_event_type`;
no event SHALL be recorded and no action SHALL be dispatched.

#### Scenario: Unknown event type rejected

- **WHEN** a correctly signed, schema-valid delivery carries
  `type: "pr.reopened"` (an undefined type)
- **THEN** the response is the uniform error envelope with code
  `unknown_event_type` and no event is recorded

### Requirement: Unsupported envelope versions are rejected by an explicit rule

The version rule SHALL be explicit: `v` MUST equal the server's supported
major version (currently `1`); any other value SHALL be rejected with the
uniform error envelope and code `unsupported_version`, whose message SHALL
name the supported version. Within a supported version, unrecognized
additional fields in the envelope or payload SHALL be ignored so newer
senders remain compatible.

#### Scenario: Future major version rejected by rule

- **WHEN** a correctly signed delivery carries `v: 2` while the server
  supports `v: 1`
- **THEN** the response is the uniform error envelope with code
  `unsupported_version` whose message names `1` as the supported version

#### Scenario: Extra fields within a supported version are ignored

- **WHEN** a correctly signed `v: 1` delivery includes an unrecognized
  optional field
- **THEN** the delivery is processed as if the field were absent

### Requirement: Deliveries are idempotent by event id

Each event carries a sender-unique `id`. Once a delivery with that id has
been recorded, any repeat delivery of the same id SHALL be answered from the
stored outcome with `duplicate: true` and SHALL NOT re-execute any side
effect (no second cleanup run, no second record).

#### Scenario: Replay returns the stored outcome

- **GIVEN** a delivery with id `E1` was accepted and recorded
- **WHEN** the identical delivery is posted again
- **THEN** the response reports `duplicate: true` with the original outcome
  and no cleanup is dispatched again

#### Scenario: Failed deliveries leave the id eligible for retry

- **GIVEN** a delivery with id `E2` failed before it was recorded
- **WHEN** the same id is delivered again
- **THEN** the delivery is processed as a first attempt, and — all dispatched
  actions being idempotent — re-dispatch is safe

### Requirement: Merged PR close triggers ephemeral-schema cleanup

When a `pr.closed` event arrives with `merged: true`, the handler SHALL
dispatch `offtake ci cleanup --pr <n>` against the deployment's configured
project and SHALL report that command's exit-code contract (`0`/`1`/`2`) in
a JSON `action` object (`kind: "schema_cleanup"`) alongside the event id. A
`pr.closed` with `merged: false` SHALL be recorded without dispatching
cleanup.

#### Scenario: Merged close runs cleanup

- **GIVEN** a valid `pr.closed` delivery with `merged: true` and `pr: 42`
- **WHEN** the handler processes it and the cleanup command exits `0`
- **THEN** the response is HTTP 200 with `action` reporting
  `kind: "schema_cleanup"` and `exit_code: 0`

#### Scenario: Unmerged close records only

- **WHEN** a `pr.closed` delivery arrives with `merged: false`
- **THEN** the event is recorded with HTTP 200 and no cleanup is dispatched

### Requirement: Cleanup failures are surfaced and keep the event id retry-eligible

A non-zero cleanup exit SHALL be surfaced to the caller as the uniform error
envelope with code `action_failed`, mentioning the PR and the exit code, and
the event id SHALL NOT be recorded in that case, so a repeat delivery
re-dispatches instead of replaying a stored outcome.

#### Scenario: Cleanup failure is surfaced, not swallowed

- **WHEN** the cleanup command exits non-zero (e.g. the drop macro is
  missing, exit `1`)
- **THEN** the response is the uniform error envelope with code
  `action_failed` mentioning the PR and the exit code, and the event id
  remains retry-eligible

### Requirement: Non-action PR events are recorded for run attribution

`pr.opened` and `pr.pushed` events SHALL be recorded durably under the
configured artifact store root with their PR number, branch, commit, project,
and occurrence time, without dispatching any side effect, so later runs and
audit entries can be attributed to a commit. If the event store cannot be
written, the delivery SHALL fail with the uniform error envelope (no event
recorded) and no action SHALL be dispatched.

#### Scenario: Push recorded durably

- **WHEN** a valid `pr.pushed` delivery arrives
- **THEN** HTTP 200 is returned and a record with the event's id, PR number,
  branch, commit, and project exists in the event store

#### Scenario: Store failure fails the delivery

- **WHEN** the event store is unreachable at write time
- **THEN** the response is the uniform error envelope with code
  `event_store_unavailable` and no cleanup is dispatched

### Requirement: Recorded events are offered to an audit-sink hook

After an event is recorded, the system SHALL emit it to a pluggable
in-process audit sink so the audit trail can persist it; with no sink
registered, recording and responses SHALL be unaffected. Audit storage
itself is owned by the audit-log capability, not this one.

#### Scenario: Emission happens after recording

- **GIVEN** an audit sink is registered
- **WHEN** a delivery is recorded
- **THEN** the sink receives the recorded event exactly once for that event
  id

#### Scenario: No sink registered is not an error

- **WHEN** a delivery is recorded with no audit sink registered
- **THEN** the response and the stored event are identical to the
  sink-registered case
