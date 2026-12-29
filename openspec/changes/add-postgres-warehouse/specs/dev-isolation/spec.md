# Spec Delta

## Purpose

Generalize dev isolation beyond the MVP's DuckDB file: every
developer's namespace is guaranteed by a schema on any warehouse type,
while the backing-file and write-lock guarantees remain for file-based
warehouses where they apply.

## MODIFIED Requirements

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
