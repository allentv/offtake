# Spec Delta

## MODIFIED Requirements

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
