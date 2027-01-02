# Spec Delta

## ADDED Requirements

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
