# audit Specification

## Purpose

Record every security- and governance-relevant action in a server-side,
append-only, tamper-evident trail with a versioned event contract, an
admin-only query API, and configurable retention — the backbone every
governance feature emits into.

## Requirements

### Requirement: Audit events conform to a committed versioned JSON Schema

Every audit event SHALL be a JSON object carrying exactly the fields `v`,
`id`, `ts`, `actor` (`{identity, type}`), `action`, `target`, `outcome`,
and `detail`, and SHALL validate against the committed JSON Schema at
`src/offtake/schemas/audit-event.v1.json`. Events that do not validate
SHALL NOT be persisted.

#### Scenario: A valid event is persisted and returned as-is

- **WHEN** an owning change emits a catalog event with all required fields
  valid
- **THEN** the persisted event, and every copy of it returned by the query
  API, validates against `src/offtake/schemas/audit-event.v1.json` with all
  eight top-level fields present

#### Scenario: Version bump changes the contract explicitly

- **WHEN** a future change makes the event shape incompatible
- **THEN** it ships a new schema file for the new `v` value rather than
  silently reinterpreting `v: 1` events

### Requirement: Event fields carry pinned formats and enum values

For schema version `v: 1`, `id` SHALL be a unique UUID, `ts` SHALL be an
RFC 3339 UTC timestamp, `actor.type` SHALL be one of `human`, `machine`,
`system`, `outcome` SHALL be one of `success`, `failure`, `denied`, and
`action` SHALL be one of the catalog actions this spec defines.

#### Scenario: An invalid event is rejected before persistence

- **WHEN** an emitted event carries an unknown `actor.type`, an unknown
  `action`, a missing required field, or a malformed `id` or `ts`
- **THEN** nothing is written to the audit trail

### Requirement: Login outcomes are recorded

Today logins are not recorded at all; `add-login` SHALL emit one
`auth.login` event per sign-in attempt: `outcome: success` on an
established session, `failure` on rejected credentials, `denied` when
throttled. The target is the session's subject; `detail` names the method
(`password` or `oidc`) and must never contain a password or verifier.

#### Scenario: Successful sign-in

- **WHEN** credentials are accepted and a session is established
- **THEN** one `auth.login` event persists with `outcome: success`, the
  subject as `actor.identity`, and `detail` naming the authentication method

#### Scenario: Rejected sign-in

- **WHEN** a sign-in attempt fails validation or is blocked by throttling
- **THEN** one `auth.login` event persists with `outcome: failure` or
  `denied` and no secret material appears in the event

### Requirement: Authorization denials and role changes are recorded

`add-rbac` SHALL emit `authz.denied` (actor: the denied principal,
target: the denied route, `outcome: denied`) for every authorization
denial, and `role.assign` / `role.revoke` (target: the affected subject,
`detail` naming the role) for every role-management change.

#### Scenario: A denied request

- **WHEN** an authenticated principal is refused a route by authorization
- **THEN** one `authz.denied` event persists naming that principal and the
  route, with `outcome: denied`

#### Scenario: A role is changed

- **WHEN** an admin assigns or revokes a subject's role
- **THEN** one `role.assign` or `role.revoke` event persists naming the
  affected subject in `target` and the role in `detail`

### Requirement: Device grants and credential lifecycle changes are recorded

`add-dev-proxy` SHALL emit `device.grant` / `device.revoke`
(target: `device:<id>`); `add-machine-credentials` SHALL emit
`credential.issue` / `credential.revoke` / `credential.rotate` (target:
`credential:<id>`). Each event records the acting principal as actor, and
`detail` SHALL never contain the credential or device secret itself.

#### Scenario: A credential is issued

- **WHEN** an admin issues a machine credential
- **THEN** one `credential.issue` event persists naming the admin as actor
  and the credential id as target, with no token material in the event

#### Scenario: A credential is revoked

- **WHEN** an admin revokes a machine credential
- **THEN** one `credential.revoke` event persists naming the credential id

### Requirement: Run triggers and reruns record the actor

The control-plane API already accepts job triggers and run reruns without
recording who asked; each such request SHALL now persist one `run.trigger`
or `run.rerun` event. The actor is the request's authenticated principal
(session subject or machine credential subject), or `system`/
`control-plane` while a deployment has no authentication layer; the target
is the job (`job:<name>`) for a trigger and the run (`run:<id>`) for a
rerun, with the resulting run id in `detail`.

#### Scenario: An operator triggers a job

- **WHEN** an authenticated operator triggers a job through the control-plane API
- **THEN** one `run.trigger` event persists naming that principal as actor
  and `job:<name>` as target, and `detail` carries the run id that was started

#### Scenario: A rejected trigger

- **WHEN** a trigger or rerun request fails (unknown job or run)
- **THEN** one event still persists with `outcome: failure` naming what was attempted

### Requirement: Apply approval decisions are recorded

Every approve/reject decision on a prod-apply request, owned by
`add-prod-apply-approval`, SHALL persist one `apply.approve` or
`apply.reject` event with the deciding principal as actor, the apply run
(`run:<id>`) as target, and the outcome of recording that decision.

#### Scenario: An admin approves an apply

- **WHEN** an admin approves a pending apply request
- **THEN** one `apply.approve` event persists naming the approver as actor
  and `run:<id>` as target

#### Scenario: An admin rejects an apply

- **WHEN** an admin rejects a pending apply request
- **THEN** one `apply.reject` event persists naming the rejector as actor

### Requirement: Settings changes are recorded

Any environment or notification settings mutation performed through the
control plane — owned by `add-environment-settings` /
`add-notification-settings` — SHALL persist one `settings.update` event
with the acting principal (an admin) as actor and `settings:environments`
or `settings:notifications` as target. Both settings screens ship
read-only first, so no such event exists yet; `detail` SHALL name only
the changed field names, never secret values (webhook URLs, passwords).

#### Scenario: A notification setting changes

- **WHEN** an admin changes a notification-settings value through the API
- **THEN** one `settings.update` event persists with target
  `settings:notifications` and `detail` listing the changed field name
  without its secret value

#### Scenario: Read-only settings views emit nothing

- **WHEN** an operator merely views the environment or notification
  settings screens
- **THEN** no audit event is written

### Requirement: Recorded CI event deliveries are recorded

After `add-ci-event-ingress` records a delivered event, it SHALL persist
one `event.receive` event with the delivery's authenticated principal
(machine) as actor, the ingested event (`event:<id>`) as target, and
`detail` naming the event type.

#### Scenario: A signed PR event is accepted

- **WHEN** the ingress accepts and records a signed `pr.closed` delivery
- **THEN** one `event.receive` event persists naming the event id as
  target and `pr.closed` in `detail`

### Requirement: The audit trail is append-only

Events SHALL only ever be appended; once written, an event SHALL NOT be
modified or deleted through any API, query parameter, or CLI command. The
store SHALL assign each event a strictly increasing sequence position with
no gaps.

#### Scenario: Later writes never touch earlier events

- **WHEN** new events are appended after existing ones exist
- **THEN** the previously stored events are byte-for-byte unchanged and
  sequence positions remain contiguous from the first event

#### Scenario: No per-event deletion surface exists

- **WHEN** an operator looks for a way to remove a single recorded event
- **THEN** no API, query parameter, or command offers one

#### Scenario: Concurrent appends keep positions contiguous

- **WHEN** two or more control-plane processes sharing the same store
  append events concurrently
- **THEN** the resulting sequence positions are strictly increasing with
  no gaps and no duplicates

### Requirement: The trail is tamper-evident and verifiable from the CLI

Each stored event SHALL carry a sha256 chain entry computed over the
previous entry and the event's canonical content, and `offtake audit
verify` SHALL check the chain: exit `0` when intact, `1` when a hash
mismatch, edit, or sequence gap is found, and `2` when the audit store
cannot be opened or read.

#### Scenario: An intact trail verifies clean

- **WHEN** `offtake audit verify` runs against an unmodified trail
- **THEN** it exits `0`

#### Scenario: A tampered or truncated trail is detected

- **WHEN** a stored event's content is altered out-of-band or trailing
  events are deleted
- **THEN** `offtake audit verify` exits `1` without modifying the store

#### Scenario: An unreadable store is a configuration error

- **WHEN** the audit store is missing or cannot be read
- **THEN** `offtake audit verify` exits `2`

#### Scenario: A trail appended by several processes verifies clean

- **WHEN** events appended concurrently by different control-plane
  processes are checked with `offtake audit verify`
- **THEN** it exits `0`

### Requirement: Admins query the audit trail over the JSON API

`GET /api/audit` SHALL return `200` with
`{"events": [...], "next_cursor": <string|null>}`. Filters `actor` (exact
match on `actor.identity`), `action` (exact match), and `since` (inclusive
lower bound on `ts`, RFC 3339) combine with AND; a malformed filter value
returns `400` with the uniform error envelope, a non-GET method returns
`405`, and unknown query parameters are ignored. A fresh deployment with
no events returns `200` with an empty `events` list.

#### Scenario: Filtering by action and actor

- **WHEN** a request asks for `?actor=alice&action=apply.approve`
- **THEN** only events whose `actor.identity` is `alice` and whose action is
  `apply.approve` are returned

#### Scenario: Malformed since parameter

- **WHEN** `since` is not a valid RFC 3339 timestamp
- **THEN** the response is `400` with `{"error": {"code", "message"}}`

#### Scenario: Empty trail

- **WHEN** `GET /api/audit` is called before any event exists
- **THEN** the response is `200` with `"events": []` and `"next_cursor": null`

### Requirement: Reading the audit trail requires the admin role

`GET /api/audit` SHALL require an authenticated identity holding the
`admin` role, resolved fresh on the request per `add-rbac`:
`401` with the uniform envelope when unauthenticated, `403` when
authenticated without admin, `200` with data for an admin.

#### Scenario: Non-admin session is refused

- **WHEN** a `viewer` or `developer` session requests `GET /api/audit`
- **THEN** the response is `403` with the uniform error envelope

#### Scenario: Admin sees the trail

- **WHEN** an `admin` role holder requests `GET /api/audit`
- **THEN** the response is `200` with the events payload

### Requirement: Pagination is cursor-based with stable newest-first order

Events SHALL be ordered newest first by their sequence position. `limit`
defaults to 50 and accepts 1–500; out-of-range or non-integer values
return `400`. When more events match than `limit`, `next_cursor` is an
opaque non-null string that, passed back as `cursor`, continues exactly
after the last returned event; when the result is exhausted it is `null`.
Pages requested while new events are being appended SHALL NOT repeat or
skip pre-existing events.

#### Scenario: First page and continuation

- **WHEN** a request with `limit=50` returns a non-null `next_cursor`
- **THEN** passing it back as `cursor` returns the next 50 matching events
  in the same order, none of which appeared on the first page

#### Scenario: Appends during pagination do not shift pages

- **WHEN** new events are appended between two paged requests
- **THEN** the second page still continues directly after the first page's
  last event with no repeats or gaps among the pre-existing events

### Requirement: Retention is configurable and defaults to keeping events

Age-based retention SHALL be configured by `OFFTAKE_AUDIT_RETENTION_DAYS`;
when unset or `0`, events are kept indefinitely (the default). When set to
a positive integer, only events older than that many days are removed, by
age — never by identity, event id, actor, or action.

#### Scenario: Default keeps everything

- **WHEN** `OFFTAKE_AUDIT_RETENTION_DAYS` is unset
- **THEN** an event a year old is still returned by `GET /api/audit`

#### Scenario: Age-based pruning only

- **WHEN** retention is set to 90 days
- **THEN** events older than 90 days are absent from queries while newer
  events remain, and no parameter exists to remove a specific newer event

### Requirement: Audit failures never block the business action

If the audit trail cannot accept a write (store unavailable, invalid
event), the originating request SHALL complete with its normal response
and an error SHALL be logged naming the failed emission — an audit outage
must never mask or reverse an outcome such as a triggered run or an
established login.

#### Scenario: Triggered run during an audit outage

- **WHEN** a run trigger succeeds but the audit store is unwritable
- **THEN** the API still returns the normal run-triggered response and an
  error is logged about the lost audit event

### Requirement: The audit trail outlives the control-plane process

Audit events SHALL be recorded to a backend that survives a restart or
rescheduling of the control-plane process. Already-recorded events, their
order, and their integrity chain SHALL remain intact and queryable after the
process is replaced, and retention SHALL continue to apply to them on the
restarted process.

#### Scenario: Events persist across a restart

- **GIVEN** audit events have been emitted
- **WHEN** the control-plane process restarts against an unchanged store
- **THEN** the query API still returns those events with their original
  timestamps, actors, and actions

#### Scenario: The integrity chain verifies after a restart

- **WHEN** the trail is verified on a process that replaced an earlier one
- **THEN** every event still hashes to its successor and the sequence is
  unbroken across the restart boundary

#### Scenario: Retention applies to the surviving trail

- **GIVEN** an age-based retention window is configured
- **WHEN** the restarted process runs its retention sweep
- **THEN** it prunes only events older than the window, leaving newer
  events — including those recorded before the restart — in place
