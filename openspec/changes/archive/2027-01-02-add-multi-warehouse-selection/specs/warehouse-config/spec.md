# Spec Delta

## ADDED Requirements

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
