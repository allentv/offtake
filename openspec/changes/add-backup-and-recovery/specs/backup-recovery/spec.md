# Spec Delta

## Purpose

Turn the docs' "Those three services are yours to back up" sentence into an
executable contract: declare which durable state must survive a disaster and
which scratch may be rebuilt, give operators a backup/restore/verify cycle
over the store root that holds all control-plane state, and prove recovery by
verified rehearsal rather than assumption.

## ADDED Requirements

### Requirement: The backup boundary declares every durable dependency

Documentation SHALL enumerate every durable dependency an operator must back
up — the artifact store root (run history, run snapshots, D7 environment
state, and control-plane operational state), the Airflow metadata database,
and the warehouse — and SHALL list the pod-local scratch explicitly excluded
as rebuildable, consistently for compose and Kubernetes deployments.

#### Scenario: Every durable dependency is named

- **WHEN** an operator reads the persistence and backup boundary section
- **THEN** the object store root, the Airflow metadata database, and the
  warehouse are each named as the operator's to back up, with a pointer to
  its restore procedure

#### Scenario: Rebuildable scratch is excluded

- **WHEN** the same section lists what is NOT backed up
- **THEN** Airflow task logs, the DuckDB warehouse file, per-run CI
  workspaces, and other pod-local scratch are classified as rebuildable and
  absent from the backup boundary

#### Scenario: The warehouse boundary follows the warehouse type

- **WHEN** the warehouse is the default local DuckDB file
- **THEN** the boundary classifies it as rebuildable scratch
- AND when `warehouse.type` is `postgres`, the warehouse is listed as a
  durable dependency to back up

### Requirement: Backing up the store root produces a complete manifest

`offtake backup create` SHALL copy every key under the configured store
root — filesystem path or `s3://` prefix — to a destination and write a
manifest recording each key with a checksum, and SHALL write the manifest
only when the full walk completes. An unreachable store SHALL exit 2 naming
the failure, with no manifest claiming a complete backup.

#### Scenario: Every key is captured on either backend

- **WHEN** a store root containing run snapshots, D7 state, and
  control-plane operational state is backed up, once with a filesystem root
  and once with an `s3://` prefix
- **THEN** the command exits 0
- AND the manifest lists every key of the source with a checksum, including
  the `control-plane/` and `approvals/` keys

#### Scenario: An unreachable store is a hard error

- **WHEN** the store root cannot be reached during the walk
- **THEN** the command exits 2 naming the failure
- AND no manifest is written that would represent the backup as complete

### Requirement: Restoring a backup never silently destroys current state

`offtake backup restore` SHALL write a backup's payload into a target store
root, refusing to overwrite keys already present in the target unless
explicitly forced, and SHALL write nothing when the manifest is missing or
unreadable. Success exits 0; a refusal or unusable backup exits 2 naming the
reason.

#### Scenario: Restore into an empty root reproduces the backup

- **WHEN** restore runs against a store root containing none of the
  manifest's keys
- **THEN** the command exits 0
- AND afterwards every manifest key exists in the target with its manifest
  checksum

#### Scenario: Existing state is protected

- **WHEN** the target root already contains keys named in the manifest and
  no force flag is given
- **THEN** the command exits 2 naming the conflict
- AND the existing keys are unchanged

#### Scenario: Forced replacement

- **WHEN** the same restore runs with the force flag set
- **THEN** the manifest's payload replaces the conflicting keys
- AND verification against the manifest passes

#### Scenario: Unusable backup writes nothing

- **WHEN** the backup's manifest is missing or unreadable
- **THEN** the command exits 2 naming the problem
- AND the target root is left untouched

### Requirement: Verification proves a restore complete and consistent

`offtake backup verify` SHALL compare every manifest key against a target —
the backup payload or a restored store root — by checksum, and SHALL walk
the audit hash chain when audit events are present. It SHALL exit 0 only
when the target is complete and consistent, exit 1 with every missing or
mismatched key or chain break named on stderr, and exit 2 when the manifest
or the store is missing or unreadable.

#### Scenario: A complete restore passes

- **WHEN** verification runs against a store root restored from its backup
- **THEN** the command exits 0 reporting the verified key count

#### Scenario: A dropped key is named

- **WHEN** a restore loses a manifest key such as
  `control-plane/roles.json`
- **THEN** the command exits 1
- AND stderr names the missing key

#### Scenario: A broken audit chain is caught

- **WHEN** every audit object is present with its manifest checksum but the
  events no longer form an unbroken hash chain
- **THEN** the command exits 1 naming the break in the chain

#### Scenario: Verification without a manifest is a configuration error

- **WHEN** no manifest exists for the target
- **THEN** the command exits 2 naming the missing manifest
- AND nothing is reported as verified

### Requirement: A restored store serves pre-disaster state through normal reads

After backup, destruction, restore, and verification, ordinary control-plane
reads SHALL observe the pre-disaster state: role assignments resolve for the
same subjects, machine credentials authenticate, approval records read their
recorded decision, and `offtake audit verify` walks the trail intact. The
full cycle SHALL be exercised automatically against both store backends.

#### Scenario: The rehearsal recovers operational state

- **GIVEN** roles, a machine credential, an approval decision, and audit
  events exist in a store root
- **WHEN** the root is backed up, destroyed, restored from the backup, and
  verified
- **THEN** verification exits 0
- AND the same roles resolve, the credential authenticates, and the approval
  reads as its recorded decision

#### Scenario: The audit trail survives the cycle on either backend

- **WHEN** the rehearsal runs against a filesystem root and against an
  `s3://` prefix
- **THEN** `offtake audit verify` exits 0 after the restore in both runs

### Requirement: Each durable dependency has a restore procedure that ends in a check

The operator runbook SHALL give restore steps for each durable dependency —
the store root via the backup commands, the Airflow metadata database, and
the warehouse — and each procedure SHALL end with a verification step that
confirms the restored data is present and usable before the stack is
declared recovered.

#### Scenario: Store-root restore ends with verification

- **WHEN** the runbook restores the artifact store root
- **THEN** its next step runs backup verification (and `offtake audit
  verify`) before the stack is declared recovered

#### Scenario: Metadata database restore ends with a check

- **WHEN** the runbook restores the Airflow metadata database
- **THEN** its verification step confirms Airflow reports a healthy
  metadatabase and pre-disaster DAG runs are still listed

#### Scenario: Warehouse restore ends with a check

- **WHEN** the runbook restores a Postgres warehouse
- **THEN** its verification step confirms previously built models are
  present and queryable before CI resumes

#### Scenario: The drill is documented for a live stack

- **WHEN** an operator follows the runbook's rehearsal section
- **THEN** it walks the full cycle — back up, destroy, restore, verify,
  re-observe state — naming the commands and their expected exit codes
