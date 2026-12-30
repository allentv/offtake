# environment-settings Specification

## Purpose

Give operators a read-only overview of the deployment's environments: what
exists in the artifact store, whether prod state is seeded for state
comparison, what context the stack runs in, and which jobs target which
environment — without shell access to the volumes.

## Requirements

### Requirement: Environment inventory lists every stored environment

The screen SHALL list every environment key present in the project's
artifact store, showing per environment whether a manifest and a catalog
exist and when artifacts were last written, for filesystem and `s3://`
artifacts roots alike.

#### Scenario: Inventory populated

- **WHEN** the artifact store holds `prod` and `dev-allen` environment keys
- **THEN** both are listed with their manifest presence and last-write time

#### Scenario: Empty store

- **WHEN** no environment has any artifacts yet
- **THEN** an empty state explains that running a build creates environments

#### Scenario: Store unreadable

- **WHEN** the artifact store cannot be read
- **THEN** the screen shows an error notice with a retry control per the
  app-shell convention, not a blank or loading-forever screen

### Requirement: Prod state bootstrap status is explicit

The screen SHALL report whether the prod environment has a `manifest.json`:
seeded, with its timestamp; or missing — and when missing SHALL display the
exact `offtake artifacts seed-state` command and state that state comparison
is degraded until state is seeded or the first apply publishes it.

#### Scenario: State seeded

- **WHEN** the prod environment has a manifest
- **THEN** the status reads seeded and shows the manifest's timestamp

#### Scenario: State missing

- **WHEN** the prod environment has no manifest
- **THEN** the screen shows the `offtake artifacts seed-state` invocation
  verbatim
- AND states that CI falls back to full builds until state exists

### Requirement: Deployment context is shown

The screen SHALL show the deployment context: the artifacts root (a
filesystem path or an `s3://` prefix), the active dev identity when one is
set (its `dev-<user>` workspace key) or that none is set, and the default
run-retry count.

#### Scenario: Local root with an identity

- **WHEN** the artifacts root is a directory and `OFFTAKE_DEV_USER` is set
- **THEN** the screen shows the root path and the `dev-<user>` environment
  key it resolves to

### Requirement: Job to environment mapping is shown

The screen SHALL list every job from the job spec with its target
environment and its apply, freshness, and defer flags, so the prod write
path and the state consumers are visible in one place.

#### Scenario: Apply job identified

- **WHEN** the spec contains an apply job targeting prod
- **THEN** the matrix marks that job as the prod writer

#### Scenario: Dev jobs listed

- **WHEN** jobs target the dev environment
- **THEN** their environment column shows `dev`
