# Spec Delta

## ADDED Requirements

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
