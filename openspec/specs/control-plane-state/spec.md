# control-plane-state Specification

## Purpose

TBD - created by archiving change add-durable-control-plane-state. Update Purpose after archive.

## Requirements

### Requirement: Operational state lives at one configurable store root

Every piece of control-plane operational state — approval records, CI
staging, role assignments, device grants, machine credentials, and audit
events —SHALL be read and written through the single configured artifact
store root (`$OFFTAKE_ARTIFACTS_ROOT`), which may be a filesystem path or an
`s3://` prefix. No component SHALL hold operational state at a path outside
that root.

#### Scenario: Either backend serves the same state

- **WHEN** the store root is a filesystem path and a role assignment is made
- **THEN** the assignment is readable from that path
- AND when the root is an `s3://` prefix the same assignment is readable
  from the equivalent key, with no code or configuration change beyond the
  root itself

#### Scenario: No component hardcodes a location

- **WHEN** the deployment is configured with an object-store root
- **THEN** no operational-state read or write targets a container-local path
  such as `/workspace/artifacts`, `/workspace/state`, `/workspace/audit`, or
  `/var/lib/offtake`

### Requirement: Operational state survives a control-plane restart

Restarting or rescheduling the control-plane process SHALL NOT lose role
assignments, device grants, machine credentials, approval records, or audit
events: the same store, serving the same content, is observed by the
restarted process.

#### Scenario: Rescheduled control plane keeps its state

- **GIVEN** roles, a machine credential, and audit events exist
- **WHEN** the control-plane process restarts against an unchanged store
- **THEN** the same roles resolve for the same subjects
- AND the same credential authenticates
- AND the audit trail still contains the earlier events, in order

#### Scenario: A decision made before restart is still visible after

- **WHEN** an approval is granted, then the control-plane process restarts
- **THEN** the gate and the API both still read that record as approved

### Requirement: Coordination records are visible across processes

A record written by one process SHALL be observable by any other process
configured with the same store root, with no shared filesystem or volume
between them.

#### Scenario: An API decision reaches the scheduler's gate

- **GIVEN** two processes sharing only a store root (no shared volume)
- **WHEN** one records an approval decision for a run
- **THEN** the other reads that run's record as decided, without restart or
  a filesystem sync step

#### Scenario: Two writers cannot tear a record

- **WHEN** a record is written while another process is reading it
- **THEN** the reader observes either the previous complete record or the new
  complete record, never a partially written one

### Requirement: An unreachable store fails closed and is reported distinctly

A store that cannot be reached SHALL NOT be treated as an empty store.
Operational-state reads SHALL fail with an explicit error distinguishing
"the store is unreachable" from "the record does not exist", and
authorization SHALL deny rather than fall back to a permissive default when
the role or credential store is unreachable.

#### Scenario: Outage is not an empty result

- **WHEN** the store root cannot be reached while roles are read
- **THEN** the read reports a store-unreachable failure rather than an empty
  role map
- AND no request is authorized on the strength of that failed read

#### Scenario: Absent record is still a clean miss

- **WHEN** the store is reachable but a specific record does not exist
- **THEN** the read reports the record as absent, and existing 404/empty
  behaviors apply unchanged
