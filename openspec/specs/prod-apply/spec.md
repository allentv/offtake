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

The system SHALL execute apply runs one at a time in the order they were
requested; a later apply SHALL compare against prod state that includes
the effects of every earlier apply, so when two applies modify the same
node the later request's version is what remains.

#### Scenario: Two applies queue

- **WHEN** two apply runs are requested while the apply slot is busy
- **THEN** they execute sequentially in request order
- AND the second apply's state comparison reflects the first apply's
  completed changes

#### Scenario: Conflicting changes, later wins

- **WHEN** two queued applies modify the same model differently
- **THEN** after both complete, prod contains the model definition from
  the second-requested apply

### Requirement: Apply runs are observable as ordinary runs

Each apply SHALL appear in run history with Queued while waiting and its
trigger time recorded, and SHALL be identifiable as an apply run.

#### Scenario: Rapid requests are all visible

- **WHEN** three applies are requested in quick succession
- **THEN** run history shows three distinct apply runs
- AND at most one is executing while the others wait

### Requirement: A failed apply does not wedge the queue

An apply run that fails SHALL be recorded as failed and SHALL NOT block
subsequent queued applies; the next apply starts after the failed one
reaches a terminal state, comparing against prod's actual current state.

#### Scenario: Failure then next apply

- **WHEN** an apply fails mid-run and another apply is queued
- **THEN** the failed run shows as failed in history
- AND the queued apply proceeds once the failed run terminates
