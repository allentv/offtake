# dev-isolation Specification

## Purpose

Give every developer a private development workspace so concurrent dev builds run
in parallel without lock contention, cross-contamination, or writes leaking toward
prod.

## Requirements

### Requirement: Each developer builds in an isolated workspace

A dev run SHALL execute against a target unique to the identified
developer — a developer-specific schema namespace **always**, and,
for file-based warehouses (DuckDB), additionally a developer-specific
backing database file — so two developers' concurrent builds never
contend on the warehouse's write mechanism or see each other's objects.
For server warehouses (Postgres), isolation SHALL come from the schema
namespace over the shared connection, with no backing file.

#### Scenario: Two developers build concurrently

- **WHEN** two engineers trigger dev builds
- **THEN** both builds complete successfully without warehouse lock errors
- AND neither build's relations are visible in the other developer's
  namespace

#### Scenario: Isolation holds against the shared warehouse

- **WHEN** a dev build runs while another dev build is writing
- **THEN** neither run reads or overwrites the other run's database file

#### Scenario: Two developers build concurrently (server warehouse)

- **WHEN** two engineers trigger dev builds against a Postgres warehouse
- **THEN** each build writes only to its own developer schema
- AND neither build's relations are visible in the other developer's
  schema

### Requirement: The developer identity is explicit and the workspace is stable

Each dev run SHALL carry an explicit developer identity (never guessed
from incidental state), and the rendered schema/file for that identity
SHALL be deterministic, so the same developer's successive builds
accumulate in their own workspace.

#### Scenario: Successive runs reuse the developer's workspace

- **WHEN** the same developer runs a dev build twice
- **THEN** the second build targets the same schema and database file as
  the first
- AND objects created by the first build are usable by the second

#### Scenario: Identity comes from explicit input

- **WHEN** a run is started without an explicit developer identity
- **THEN** it does not resolve to any developer's workspace (it uses the
  designated non-personal target, such as CI)

### Requirement: Dev runs can never write prod

The system SHALL guarantee that a run carrying a developer identity
resolves to a dev target only; the prod target SHALL be unreachable for
such runs regardless of job configuration.

#### Scenario: Prod untouched by dev build

- **WHEN** a dev-identified run completes
- **THEN** the prod warehouse's stored state and prod manifest are
  unchanged

### Requirement: Dev builds emit their own state baseline

Each dev build SHALL persist its run artifacts (manifest, results) under
the developer's environment in the artifact layout, so state comparisons
(e.g. defer against dev, reviewing a change before shipping) can use that
developer's baseline without touching prod artifacts.

#### Scenario: Dev manifest retrievable per developer

- **WHEN** a dev build completes
- **THEN** its manifest is retrievable under that developer's environment
  path in the artifact store
- AND prod artifacts for the same project are unaffected
