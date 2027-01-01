# warehouse-config Specification

## Purpose

Select the warehouse dbt builds against purely from environment —
defaulting to the MVP's DuckDB file so existing flows are untouched,
and supporting server warehouses (Postgres proven) so production
deployments build against databases the operator runs outside the
control-plane release.

## Requirements

### Requirement: The warehouse type is selected by environment with DuckDB as the default

Offtake SHALL render the dbt profile's warehouse connection from
environment configuration: with `OFFTAKE_WAREHOUSE_TYPE` unset or
`duckdb`, builds target the DuckDB file exactly as today; with
`postgres`, builds target a Postgres database configured by
`OFFTAKE_DB_*` connection variables — without requiring edits to the
profile file. Unknown or missing type/connection values SHALL fail
before a build starts with the standard configuration-error behavior.

#### Scenario: Unset type keeps DuckDB behavior

- **WHEN** a build runs without `OFFTAKE_WAREHOUSE_TYPE` set
- **THEN** the rendered profile targets the DuckDB file at the
  configured path
- AND no Postgres connection value is required

#### Scenario: Postgres selected by environment

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=postgres` and the `OFFTAKE_DB_*`
  connection variables are set
- **THEN** the rendered profile targets that Postgres database for the
  active target (dev, CI, or prod)

#### Scenario: Incomplete server-warehouse configuration fails early

- **WHEN** the type is `postgres` but a required connection variable is
  unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

### Requirement: Server-warehouse builds persist the same state contract

A build against a server warehouse SHALL persist its artifacts under
the same D7 layout (`<root>/<project>/<env>/manifest.json` alongside
`run_results.json` and `catalog.json`) as a DuckDB build, so state
compare, catalog, and lineage behave identically regardless of
warehouse type.

#### Scenario: Postgres build produces comparable state

- **WHEN** a Postgres-targeted build completes
- **THEN** its manifest persists under the same environment path a
  DuckDB build would use
- AND a subsequent state-based build compares against it unchanged
