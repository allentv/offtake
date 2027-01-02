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

### Requirement: The BigQuery warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=bigquery`, builds SHALL target a BigQuery
dataset configured by `OFFTAKE_DB_PROJECT` (GCP project), `OFFTAKE_DB_DATASET`
(dataset), and `OFFTAKE_DB_KEYFILE` (service-account key file path) — without
requiring edits to the profile file. Any of those variables unset SHALL fail
before a build starts with the standard configuration-error behavior.

#### Scenario: BigQuery selected by environment

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=bigquery` with `OFFTAKE_DB_PROJECT`,
  `OFFTAKE_DB_DATASET`, and `OFFTAKE_DB_KEYFILE` set
- **THEN** the rendered profile targets that BigQuery dataset for the active
  target (dev, CI, or prod)
- AND the rendered output carries the BigQuery connection fields
  `method`, `project`, `dataset`, and `keyfile` and no file `path` (the
  chokepoint's dict; the stack template carries `method`, `project`, and
  `keyfile` and renders the dataset selector as `schema`, because dbt
  normalizes `dataset` into `schema` and rejects a profile carrying both
  keys)

#### Scenario: Incomplete BigQuery configuration fails early

- **WHEN** the type is `bigquery` but `OFFTAKE_DB_KEYFILE` (or any other
  required BigQuery variable) is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

### Requirement: The Redshift warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=redshift`, builds SHALL target a Redshift
database configured by the existing server-warehouse connection variables
`OFFTAKE_DB_HOST`, `OFFTAKE_DB_NAME`, `OFFTAKE_DB_USER`, and
`OFFTAKE_DB_PASSWORD`, with `OFFTAKE_DB_PORT` and `OFFTAKE_DB_SSLMODE`
optional — without requiring edits to the profile file. Any of those
required variables unset SHALL fail before a build starts with the standard
configuration-error behavior.

#### Scenario: Redshift selected by environment

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=redshift` with `OFFTAKE_DB_HOST`,
  `OFFTAKE_DB_NAME`, `OFFTAKE_DB_USER`, and `OFFTAKE_DB_PASSWORD` set
- **THEN** the rendered profile targets that Redshift database for the
  active target (dev, CI, or prod)
- AND the rendered output carries the Redshift connection fields `host`,
  `port`, `dbname`, `user`, `password`, and `sslmode` and no file `path`

#### Scenario: Incomplete Redshift configuration fails early

- **WHEN** the type is `redshift` but `OFFTAKE_DB_HOST` (or any other
  required connection variable) is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

### Requirement: The Snowflake warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=snowflake`, builds SHALL target a Snowflake
warehouse configured by `OFFTAKE_DB_ACCOUNT`, `OFFTAKE_DB_WAREHOUSE`,
`OFFTAKE_DB_NAME` (database), `OFFTAKE_DB_USER`, and `OFFTAKE_DB_PASSWORD`,
with `OFFTAKE_DB_ROLE` optional — without requiring edits to the profile
file. Any of those required variables unset SHALL fail before a build starts
with the standard configuration-error behavior.

#### Scenario: Snowflake selected by environment

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=snowflake` with `OFFTAKE_DB_ACCOUNT`,
  `OFFTAKE_DB_WAREHOUSE`, `OFFTAKE_DB_NAME`, `OFFTAKE_DB_USER`, and
  `OFFTAKE_DB_PASSWORD` set
- **THEN** the rendered profile targets that Snowflake warehouse for the
  active target (dev, CI, or prod)
- AND the rendered output carries the Snowflake connection fields `account`,
  `warehouse`, `database`, `user`, `password`, and `role` when set, and no
  file `path` (the chokepoint's dict; the stack template renders the
  database selector as `dbname`, because dbt normalizes `dbname` into
  `database` and rejects a profile carrying both keys)

#### Scenario: Incomplete Snowflake configuration fails early

- **WHEN** the type is `snowflake` but `OFFTAKE_DB_ACCOUNT` (or any other
  required Snowflake variable) is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

### Requirement: Adding a warehouse type leaves the existing ones untouched

Rendering for `duckdb`, `postgres`, and `databricks` SHALL keep every
existing field byte-identical to before this change — fields introduced for
the new types SHALL render inert-empty on them, per the stack profile
template's documented contract — and a build against any newly supported
type SHALL persist its state under the same D7 layout every other type
uses.

#### Scenario: Existing warehouse selections are unchanged

- **WHEN** a build runs with `OFFTAKE_WAREHOUSE_TYPE` unset, `duckdb`,
  `postgres`, or `databricks`
- **THEN** every pre-existing field of the rendered profile is
  byte-identical to before this change, and the new types' fields render
  present but inert-empty
- AND an unknown type still fails before a build starts, naming the variable
  and the accepted values

#### Scenario: A new warehouse produces comparable state

- **WHEN** a BigQuery-, Redshift-, or Snowflake-targeted build completes
- **THEN** its manifest persists under the same environment path a DuckDB
  build would use
- AND a subsequent state-based build compares against it unchanged
