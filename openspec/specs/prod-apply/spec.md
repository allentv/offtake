# prod-apply Specification

## Purpose

Make the state-aware apply job the single, serialized write path into the
production warehouse: applies queue FIFO, one at a time, and the last
writer wins against then-current prod state.

## Requirements

### Requirement: Only apply jobs may write prod

The system SHALL restrict production-target writes to jobs declared as
apply jobs; a non-apply job configured with the prod target SHALL be
rejected at validation with the job named in the error, before any
orchestrator state changes.

#### Scenario: Non-apply prod job rejected

- **WHEN** a job spec containing a non-apply job targeting prod is
  validated for deployment
- **THEN** validation fails naming the offending job
- AND no orchestrator state changes

#### Scenario: Apply job validated cleanly

- **WHEN** a well-formed spec whose prod-target job is declared an apply
  job is validated
- **THEN** validation succeeds with no errors

### Requirement: Apply builds only the modified state

An apply run SHALL build only nodes changed relative to the current prod
manifest (state comparison), leaving unmodified prod relations untouched,
and SHALL succeed as a no-op when nothing has changed.

#### Scenario: Changed model ships

- **WHEN** an apply runs after a developer modified one model and its
  children
- **THEN** only that model and its downstream dependents are built in prod
- AND unmodified relations are not rebuilt

#### Scenario: Nothing changed

- **WHEN** an apply runs with no changes relative to prod state
- **THEN** the run succeeds without building any node

### Requirement: Applies serialize FIFO with last-writer-wins

The system SHALL execute apply runs one at a time; a gated apply enters
the queue when its approval is granted, so approvals' grant order — not
request-time order — sequences gated applies, and an undecided request
SHALL hold no queue position. A later apply SHALL compare against prod
state that includes the effects of every earlier apply, so when two
applies modify the same node the later-released request's version is
what remains.

#### Scenario: Two applies queue

- **WHEN** two apply runs are approved while the apply slot is busy
- **THEN** they execute sequentially in the order their approvals were
  granted
- AND the second apply's state comparison reflects the first apply's
  completed changes

#### Scenario: Pending request holds no slot

- **WHEN** an apply request sits undecided while another approved apply
  runs and completes
- **THEN** the pending request has not occupied the apply-pool slot
- AND the approved apply's outcome is unaffected

#### Scenario: Conflicting changes, later wins

- **WHEN** two released applies modify the same model differently
- **THEN** after both complete, prod contains the model definition from
  the second-released apply

### Requirement: Apply runs are observable as ordinary runs

Each apply SHALL appear in run history showing its approval state —
Pending approval while its approval request is undecided, Queued while
waiting for the apply slot after approval — with its trigger time
recorded, and SHALL be identifiable as an apply run; runs of an
`approval_exempt` job appear as they do without the gate.

#### Scenario: Rapid requests are all visible

- **WHEN** three applies are requested in quick succession
- **THEN** run history shows three distinct apply runs
- AND at most one is executing while the others wait

#### Scenario: Undecided apply reads as Pending approval

- **WHEN** an apply run's approval request has not been decided
- **THEN** run history shows that run with a Pending approval status
  rather than Queued or Running

### Requirement: A failed apply does not wedge the queue

An apply run that fails SHALL be recorded as failed and SHALL NOT block
subsequent queued applies; the next apply starts after the failed one
reaches a terminal state, comparing against prod's actual current state.

#### Scenario: Failure then next apply

- **WHEN** an apply fails mid-run and another apply is queued
- **THEN** the failed run shows as failed in history
- AND the queued apply proceeds once the failed run terminates

### Requirement: Apply runs await approval before any prod write

Every apply run SHALL hold at `pending-approval` from its creation —
whether created by an API/UI trigger, a rerun, or the scheduler — until
an approval releases it, and SHALL NOT start its prod-write chain
(fetch, build, publish) before that decision; a pending request SHALL
hold no apply-pool slot. A run of an apply job declared
`approval_exempt` SHALL start immediately with no approval request.

#### Scenario: Manual trigger pends

- **WHEN** an apply job is triggered through the API
- **THEN** a run is created and returned with approval status pending
- AND no dbt command executes before an approval

#### Scenario: Scheduled apply is gated too

- **WHEN** the scheduler creates a run of a scheduled apply job that is
  not `approval_exempt`
- **THEN** the run's approval request exists as pending before any
  prod-write task executes

#### Scenario: Approval releases the run

- **WHEN** an admin approves a pending apply request
- **THEN** the run proceeds into the existing apply-pool queue
- AND the pool serialization, last-writer-wins state comparison, and
  success-only manifest publish behave exactly as without the gate

#### Scenario: The decision reaches the gate without a shared volume

- **GIVEN** the control-plane API and the scheduler run in separate
  processes with no shared filesystem, both configured with the same store
  root
- **WHEN** an admin approves a pending apply request
- **THEN** the gate reads that run's record as approved and releases the run
- AND the run does not wait on a path the two processes do not both reach

#### Scenario: Rerun requests fresh approval

- **WHEN** an apply run that was approved or rejected is rerun
- **THEN** the new run enters pending-approval with its own approval
  request

#### Scenario: Exempt job bypasses the gate

- **WHEN** a run of an apply job declared `approval_exempt: true` is
  created by any trigger path
- **THEN** it starts without an approval request

### Requirement: Approval decisions are made through the API

The API SHALL expose `GET /api/apply-requests` (undecided requests by
default, filterable by status), and
`POST /api/apply-requests/{run_id}/approve` and
`POST /api/apply-requests/{run_id}/reject` to decide one, all on the
uniform error envelope: unknown run → 404 `not_found`; already decided →
409 `already_decided`; a run no longer awaiting approval (terminal) →
409 `run_not_awaiting`; wrong method → 405 `method_not_allowed`.

#### Scenario: Unknown request

- **WHEN** approve is posted for a run id with no approval request
- **THEN** the response is the 404 `not_found` envelope

#### Scenario: Double decision

- **WHEN** reject is posted for a request already approved
- **THEN** the response is the 409 `already_decided` envelope
- AND the recorded decision is unchanged

#### Scenario: Run died while pending

- **WHEN** approve is posted for a still-pending request whose run has
  already reached a terminal state
- **THEN** the response is the 409 `run_not_awaiting` envelope
- AND the record stays pending until rejected

#### Scenario: Concurrent decisions across control-plane processes

- **WHEN** two decision requests for the same pending approval are
  processed concurrently on different control-plane processes sharing the
  same store
- **THEN** exactly one succeeds and records its decision
- AND the other receives the 409 `already_decided` envelope

### Requirement: Approval records carry decision state

An approval record SHALL carry run id, job, status
(`pending`|`approved`|`rejected`), requester, requested_at, and — once
decided — approver, decided_at, and reason; the list endpoint SHALL
return records under `apply_requests`.

#### Scenario: List pending requests

- **WHEN** `GET /api/apply-requests` is called while requests are
  undecided
- **THEN** the response body `{"apply_requests": [...]}` lists each one
  with job, run id, requester, and requested_at

#### Scenario: Approve succeeds

- **WHEN** an admin posts approve for a pending request
- **THEN** the response is 200 with the record in status `approved`,
  naming the approver and the decision time

#### Scenario: Reject records the reason

- **WHEN** an admin posts reject with a reason
- **THEN** the response is 200 with the record in status `rejected` and
  the reason echoed back

### Requirement: Requester and approver must differ

When the requester and the approver resolve to the same known identity,
the decision endpoint SHALL refuse with the 403 `separation_of_duties`
error envelope and leave the request pending; a scheduler-created
request carries no user requester and may be approved by any admin.

#### Scenario: Self-approval refused

- **WHEN** the identity that requested an apply posts its approval
- **THEN** the response is the 403 `separation_of_duties` envelope
- AND the request remains pending

#### Scenario: Second pair of hands

- **WHEN** a different admin from the requester approves the request
- **THEN** the approval succeeds

### Requirement: Only admins decide approvals

The approve and reject endpoints SHALL require the admin role, with the
caller's roles resolved fresh from the identity on every request (role
definitions and resolution semantics belong to the `add-rbac`
dependency); a caller without admin SHALL receive the 403 `forbidden`
envelope.

#### Scenario: Non-admin attempt

- **WHEN** a caller holding only developer or viewer role posts an
  approval decision
- **THEN** the response is the 403 `forbidden` envelope
- AND the request status is unchanged

#### Scenario: Role change applies immediately

- **WHEN** an identity's roles are changed to admin and it then posts a
  decision without re-authenticating
- **THEN** the decision succeeds under the freshly resolved roles

### Requirement: Approval requests do not expire

An undecided approval request SHALL NOT time out or auto-decide: it
remains pending indefinitely until an admin decides it or its run is
removed from orchestrator history. A request whose run no longer exists
SHALL NOT appear in the list, and deciding it SHALL return 404
`not_found`.

#### Scenario: Age does not decide

- **WHEN** a request created days ago is listed
- **THEN** it is still status `pending` with no decision recorded

#### Scenario: Run removed

- **WHEN** a pending apply run is cleared from orchestrator history
- **THEN** its request disappears from the list and deciding it returns
  the 404 `not_found` envelope

### Requirement: Rejection terminates the run without writing prod

A rejection SHALL terminate the apply run without executing the
prod-write chain — no dbt command runs, no manifest is published, prod
state is untouched — SHALL leave the record in status `rejected` with
its reason retained, and SHALL NOT block later applies.

#### Scenario: Rejected before execution

- **WHEN** an admin rejects a pending apply request
- **THEN** the run terminates without any dbt command executing
- AND the prod manifest is unchanged

#### Scenario: Queue not wedged

- **WHEN** a request is rejected while another approved apply waits
- **THEN** the approved apply proceeds normally

### Requirement: Decisions emit audit events

Every approve and reject SHALL emit an audit event carrying the acting
identity, the decision, the target run and job, the reason (for
rejections), and a timestamp, through the platform audit hook whose
persistence is owned by the `add-audit-log` change.

#### Scenario: Approval audited

- **WHEN** an admin approves a request
- **THEN** an audit event is emitted naming the approver, the run, and
  the approve action

#### Scenario: Rejection audited with reason

- **WHEN** an admin rejects a request with a reason
- **THEN** an audit event is emitted carrying the reason and the actor

### Requirement: Job specs may exempt a job from approval gating

The job spec SHALL accept an optional boolean `approval_exempt` on apply
jobs (default false) that exempts that job's applies from the approval
gate on every trigger path; it SHALL be rejected at validation — naming
the job — when not a boolean or set on a non-apply job. Unknown keys
SHALL remain rejected and spec `version: 1` stays unchanged, so specs
written before this change validate as-is with their applies gated.

#### Scenario: Exempt scheduled apply runs ungated

- **WHEN** a spec declares a job with `apply: true`,
  `approval_exempt: true`, and a schedule
- **THEN** validation succeeds
- AND runs created for that job start without an approval request

#### Scenario: Existing spec unchanged

- **WHEN** a `version: 1` spec written before this change is validated
- **THEN** it validates with no errors
- AND its apply jobs are gated

#### Scenario: Wrong type rejected

- **WHEN** `approval_exempt` is set to a non-boolean on an apply job
- **THEN** validation fails naming the job

#### Scenario: Non-apply job rejected

- **WHEN** `approval_exempt: true` is set on a job without
  `apply: true`
- **THEN** validation fails naming the job

### Requirement: Pending approvals are reviewable in the control plane

The control plane SHALL offer an Approvals screen, reachable from the
left navigation under Orchestration, that lists pending apply requests
with job, run, requester, and request time and offers approve and
reject actions per request; the screen SHALL be deep-linkable.

#### Scenario: Pending request visible

- **WHEN** an apply request is pending and the Approvals screen is
  opened
- **THEN** the request is listed with its job, run id, requester, and
  request time

#### Scenario: Decide from the screen

- **WHEN** an admin rejects a listed request with a reason from the
  screen
- **THEN** the request leaves the pending list
- AND its run stops waiting
