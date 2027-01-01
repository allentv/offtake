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

### Requirement: The Databricks warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=databricks`, builds SHALL target a
Databricks SQL warehouse configured by `OFFTAKE_DB_HOST`,
`OFFTAKE_DB_NAME` (catalog), `OFFTAKE_DB_TOKEN` (personal access
token), and `OFFTAKE_DB_HTTP_PATH` — without requiring edits to the
profile file. Any of those variables unset SHALL fail before a build
starts with the standard configuration-error behavior.

#### Scenario: Databricks selected by environment

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=databricks` with `OFFTAKE_DB_HOST`,
  `OFFTAKE_DB_NAME`, `OFFTAKE_DB_TOKEN`, and `OFFTAKE_DB_HTTP_PATH` set
- **THEN** the rendered profile targets that Databricks SQL warehouse
  for the active target (dev, CI, or prod)
- AND the rendered output carries the Databricks connection fields
  `host`, `catalog`, `token`, and `http_path` and no file `path`

#### Scenario: Incomplete Databricks configuration fails early

- **WHEN** the type is `databricks` but `OFFTAKE_DB_HTTP_PATH` (or any
  other required Databricks variable) is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

#### Scenario: DuckDB and Postgres behavior unchanged

- **WHEN** a build runs with `OFFTAKE_WAREHOUSE_TYPE` unset, `duckdb`,
  or `postgres`
- **THEN** the rendered profile is identical to before this capability
  existed, including the postgres fail-early behavior
