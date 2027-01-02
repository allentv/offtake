# Spec Delta

## Purpose

Where control-plane operational state lives — one configurable store root
serving either backend — and the guarantees that it survives a
control-plane restart, is visible across processes, and is created and
updated atomically when several control-plane processes share it.

## ADDED Requirements

### Requirement: Concurrent updates to shared records are atomic across processes

A read-modify-write of one operational-state record by a control-plane
process SHALL be conditional on the exact version the process read: when
two processes update the same record concurrently, one update SHALL
persist, the other SHALL NOT silently overwrite it, and the losing writer
SHALL observe the persisted value before deciding its next step (retry or
a distinct conflict outcome). This replaces process-local locks for shared
records.

#### Scenario: Concurrent updates cannot lose an acknowledged write

- **WHEN** two control-plane processes update the same record from the
  same read version and the store accepts one update
- **THEN** the other update is rejected by its precondition
- AND the losing writer re-reads the persisted value before proceeding, so
  no acknowledged update is lost

### Requirement: Coordination records can be created exactly once

The store SHALL offer create-if-absent semantics for coordination records:
when two processes concurrently create the same key, exactly one creation
succeeds and the other fails with a distinct already-exists outcome,
leaving the first creator's record intact. This backs exactly-once
sequence positions and exclusive claims.

#### Scenario: Second concurrent creator is refused

- **WHEN** one process has created a coordination record and another
  process concurrently attempts to create the same key
- **THEN** the second creation fails with an already-exists outcome
- AND the first creator's record is unchanged
