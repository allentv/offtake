# Spec Delta

## ADDED Requirements

### Requirement: Warehouse authentication methods are selected by environment

`OFFTAKE_DB_AUTH_METHOD` SHALL select a warehouse authentication method:
`pat` or `oauth` for `databricks`, `service-account`, `oauth`, or
`oauth-secrets` for `bigquery`, `database` or `iam` for `redshift`,
`keypair` or `workload_identity` for `snowflake`. A value outside the
selected type's set SHALL fail before a build starts with the standard
configuration-error behavior, naming the variable and the accepted values.
The variable SHALL be inert for `duckdb` and `postgres`.

#### Scenario: Unknown authentication method fails early

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=redshift` and
  `OFFTAKE_DB_AUTH_METHOD=oauth` — a BigQuery method — are set
- **THEN** the run fails with a configuration error naming
  `OFFTAKE_DB_AUTH_METHOD` and the accepted values `database` and `iam`
  (exit 2 on the CLI path) before any build starts

#### Scenario: Authentication method is inert for DuckDB and Postgres

- **WHEN** a build runs with `OFFTAKE_WAREHOUSE_TYPE` unset, `duckdb`, or
  `postgres` while `OFFTAKE_DB_AUTH_METHOD` is set
- **THEN** the rendered profile is byte-identical to the same build with
  `OFFTAKE_DB_AUTH_METHOD` unset, and no error is raised

### Requirement: Unset authentication method keeps existing renderings

With `OFFTAKE_DB_AUTH_METHOD` unset, the rendered profile for every
warehouse type SHALL be byte-identical to its rendering before this
change — Databricks personal access token, BigQuery `service-account`,
Redshift password, Snowflake password — so existing deployments keep
working with no configuration change.

#### Scenario: Default method renderings are byte-identical

- **WHEN** `databricks`, `bigquery`, `redshift`, and `snowflake` render
  with `OFFTAKE_DB_AUTH_METHOD` unset and the same `OFFTAKE_DB_*`
  connection variables as before
- **THEN** each rendered output equals its pre-change bytes field for
  field, including `token` for Databricks, `method: service-account` and
  `keyfile` for BigQuery, `password` for Redshift and Snowflake
- AND no new variable is required

### Requirement: Expired or rotated warehouse credentials fail a build cleanly

A build started with an expired, revoked, or otherwise invalid warehouse
credential SHALL fail at its first connection attempt — before any
warehouse statement executes — with the standard build-failure exit code,
leaving previously persisted artifacts and state intact. A credential
rotated between builds SHALL be used by the next build without any
Offtake configuration change.

#### Scenario: Build started with an expired credential fails before executing

- **WHEN** a build starts against a warehouse whose credential has expired
  or been revoked
- **THEN** the run fails at the first connection attempt with the standard
  build-failure exit code (1)
- AND no warehouse statement executes and the previously persisted
  manifest and artifacts remain intact

#### Scenario: Rotated credentials are used by the next build

- **WHEN** the operator rotates the credential in the runner's
  environment or replaces a mounted key file in place
- **THEN** the next build authenticates with the new credential without
  any change to Offtake's configuration or profile file

#### Scenario: Exchange-based methods hold no pre-minted access token

- **WHEN** a build runs with `databricks` `oauth`, `bigquery` `oauth`,
  `redshift` `iam`, or `snowflake` `workload_identity` with a cloud
  provider
- **THEN** neither the required environment variables nor the rendered
  profile contains a pre-minted access token — only identifiers, a client
  secret, or nothing

## MODIFIED Requirements

### Requirement: The Databricks warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=databricks`, builds SHALL target a
Databricks SQL warehouse configured by `OFFTAKE_DB_HOST`,
`OFFTAKE_DB_NAME` (catalog), `OFFTAKE_DB_HTTP_PATH`, and the credential
of the selected `OFFTAKE_DB_AUTH_METHOD` — `OFFTAKE_DB_TOKEN` (personal
access token) by default — without requiring edits to the profile file.
Any variable the selected method requires unset SHALL fail before a
build starts with the standard configuration-error behavior.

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

#### Scenario: Databricks OAuth M2M authentication selected

- **WHEN** the type is `databricks`, `OFFTAKE_DB_AUTH_METHOD=oauth`, and
  `OFFTAKE_DB_HOST`, `OFFTAKE_DB_NAME`, `OFFTAKE_DB_HTTP_PATH`,
  `OFFTAKE_DB_CLIENT_ID`, and `OFFTAKE_DB_CLIENT_SECRET` are set with
  `OFFTAKE_DB_TOKEN` unset
- **THEN** the rendered output carries `auth_type` `oauth`, `client_id`,
  and `client_secret` alongside `host`, `catalog`, and `http_path`, and
  no `token` field
- AND the run does not fail for the unset `OFFTAKE_DB_TOKEN`

#### Scenario: Incomplete Databricks OAuth M2M configuration fails early

- **WHEN** the type is `databricks`, the method is `oauth`, and
  `OFFTAKE_DB_CLIENT_ID` or `OFFTAKE_DB_CLIENT_SECRET` is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

### Requirement: The BigQuery warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=bigquery`, builds SHALL target a BigQuery
dataset configured by `OFFTAKE_DB_PROJECT` (GCP project),
`OFFTAKE_DB_DATASET` (dataset), and the credential of the selected
`OFFTAKE_DB_AUTH_METHOD` — `OFFTAKE_DB_KEYFILE` (service-account) by
default — without requiring edits to the profile file. Any variable the
selected method requires unset SHALL fail before a build starts with the
standard configuration-error behavior.

#### Scenario: BigQuery selected by environment

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=bigquery` with `OFFTAKE_DB_PROJECT`,
  `OFFTAKE_DB_DATASET`, and `OFFTAKE_DB_KEYFILE` set
- **THEN** the rendered profile targets that BigQuery dataset for the active
  target (dev, CI, or prod)
- AND the rendered output carries the BigQuery connection fields
  `method`, `project`, `dataset`, and `keyfile` and no file `path`

#### Scenario: Incomplete BigQuery configuration fails early

- **WHEN** the type is `bigquery` but `OFFTAKE_DB_KEYFILE` (or any other
  required BigQuery variable) is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

#### Scenario: BigQuery alternate authentication methods selected

- **WHEN** the type is `bigquery` and `OFFTAKE_DB_AUTH_METHOD` is `oauth`
  with `OFFTAKE_DB_PROJECT` and `OFFTAKE_DB_DATASET` set, or
  `oauth-secrets` with `OFFTAKE_DB_TOKEN` additionally set
- **THEN** the rendered output carries `method` `oauth` or `oauth-secrets`
  with `project` and `dataset`, and the credential field the method does
  not use (`keyfile` or `token`) is absent
- AND `OFFTAKE_DB_KEYFILE` is not required for `oauth`, nor
  `OFFTAKE_DB_TOKEN` for `oauth`

#### Scenario: Incomplete BigQuery oauth-secrets configuration fails early

- **WHEN** the type is `bigquery`, the method is `oauth-secrets`, and
  `OFFTAKE_DB_TOKEN` is unset
- **THEN** the run fails with a configuration error naming
  `OFFTAKE_DB_TOKEN` (exit 2 on the CLI path)

### Requirement: The Redshift warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=redshift`, builds SHALL target a Redshift
database configured by the existing connection variables
`OFFTAKE_DB_HOST`, `OFFTAKE_DB_NAME`, `OFFTAKE_DB_USER`, and
`OFFTAKE_DB_PORT`/`OFFTAKE_DB_SSLMODE` (optional) plus the credential of
the selected `OFFTAKE_DB_AUTH_METHOD` — `OFFTAKE_DB_PASSWORD` by
default — without requiring edits to the profile file. Any variable the
selected method requires unset SHALL fail before a build starts with the
standard configuration-error behavior.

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

#### Scenario: Redshift IAM authentication selected

- **WHEN** the type is `redshift`, `OFFTAKE_DB_AUTH_METHOD=iam`, with
  `OFFTAKE_DB_HOST`, `OFFTAKE_DB_NAME`, `OFFTAKE_DB_USER`,
  `OFFTAKE_DB_CLUSTER_ID`, and `OFFTAKE_DB_REGION` set and
  `OFFTAKE_DB_PASSWORD` unset
- **THEN** the rendered output carries `method` `iam`, `cluster_id`,
  `region`, and an `iam_profile` defaulting to empty — the runner's
  default AWS credential chain — and no `password` field

#### Scenario: Incomplete Redshift IAM configuration fails early

- **WHEN** the type is `redshift`, the method is `iam`, and
  `OFFTAKE_DB_CLUSTER_ID` or `OFFTAKE_DB_REGION` is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

### Requirement: The Snowflake warehouse is selected by environment

With `OFFTAKE_WAREHOUSE_TYPE=snowflake`, builds SHALL target a Snowflake
warehouse configured by `OFFTAKE_DB_ACCOUNT`, `OFFTAKE_DB_WAREHOUSE`,
`OFFTAKE_DB_NAME` (database), `OFFTAKE_DB_USER` (with `OFFTAKE_DB_ROLE`
optional) plus the credential of the selected `OFFTAKE_DB_AUTH_METHOD` —
`OFFTAKE_DB_PASSWORD` by default — without requiring edits to the
profile file. Any variable the selected method requires unset SHALL fail
before a build starts with the standard configuration-error behavior.

#### Scenario: Snowflake selected by environment

- **WHEN** `OFFTAKE_WAREHOUSE_TYPE=snowflake` with `OFFTAKE_DB_ACCOUNT`,
  `OFFTAKE_DB_WAREHOUSE`, `OFFTAKE_DB_NAME`, `OFFTAKE_DB_USER`, and
  `OFFTAKE_DB_PASSWORD` set
- **THEN** the rendered profile targets that Snowflake warehouse for the
  active target (dev, CI, or prod)
- AND the rendered output carries the Snowflake connection fields `account`,
  `warehouse`, `database`, `user`, `password`, and `role` when set, and no
  file `path`

#### Scenario: Incomplete Snowflake configuration fails early

- **WHEN** the type is `snowflake` but `OFFTAKE_DB_ACCOUNT` (or any other
  required Snowflake variable) is unset
- **THEN** the run fails with a configuration error naming the missing
  variable (exit 2 on the CLI path)

#### Scenario: Snowflake key-pair and workload-identity authentication selected

- **WHEN** the type is `snowflake` and `OFFTAKE_DB_AUTH_METHOD` is
  `keypair` with `OFFTAKE_DB_PRIVATE_KEY_PATH` set, or
  `workload_identity` with `OFFTAKE_DB_WORKLOAD_IDENTITY_PROVIDER` set to
  `AWS`, `AZURE`, `GCP`, or `OIDC` (with `OFFTAKE_DB_TOKEN` additionally
  set for `OIDC`)
- **THEN** the rendered output carries `method` `keypair` with
  `private_key_path` or `method` `workload_identity` with
  `workload_identity_provider`, and no `password` field

#### Scenario: Incomplete Snowflake authentication configuration fails early

- **WHEN** the type is `snowflake`, the method is `keypair`, and
  `OFFTAKE_DB_PRIVATE_KEY_PATH` is unset — or the method is
  `workload_identity` and `OFFTAKE_DB_WORKLOAD_IDENTITY_PROVIDER` is
  unset or not one of `AWS`, `AZURE`, `GCP`, `OIDC`, or is `OIDC`
  without `OFFTAKE_DB_TOKEN`
- **THEN** the run fails with a configuration error naming the missing or
  invalid variable (exit 2 on the CLI path)
