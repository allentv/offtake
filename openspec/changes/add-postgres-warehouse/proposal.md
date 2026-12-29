# Proposal

## Why

Docker compose is the MVP path (MVP-SCOPE D4); production deployment
means the helm chart, and a production control plane must build dbt
projects against a **server warehouse** the operator runs — data lives
outside the control-plane release. Today everything is DuckDB-shaped:
the sample profile renders only a DuckDB file, `profiles.py`
`render_target`/`dev_workspace` emit `type: duckdb` outputs, and the
`dev-isolation` spec hard-codes "a developer-specific backing database
file" and "warehouse write lock" — requirements a Postgres-backed run
would violate outright. Users' real projects already bring their own
`profiles.yml` (the CLI passes env through), but nothing in Offtake
itself — sample, renderer, or spec — can demonstrate or guarantee a
server-warehouse build, so the k8s production story has no warehouse to
point at. MVP-SCOPE D6 deferred Postgres "for the MVP"; we are past the
MVP.

## What Changes

- **Environment-selected warehouse type**: the sample profile gains a
  type switch driven by `OFFTAKE_WAREHOUSE_TYPE` (default `duckdb` —
  zero behavior change when unset) with a Postgres output configured
  from `OFFTAKE_DB_*` connection env vars, covering dev, CI, and prod
  targets.
- **Type-aware dev isolation in the renderer**: `profiles.py`
  `render_target`/`dev_workspace` render schema-only isolation for
  server warehouses (the per-developer `dbt_<user>` schema already
  derived today; no backing file) while DuckDB keeps file + schema
  unchanged. Same env contract either way (`OFFTAKE_DEV_SCHEMA` /
  `OFFTAKE_DEV_PATH`).
- **Images ship the adapter**: runner and airflow images must provide
  the dbt Postgres adapter (verify what `dbt-oss` bundles; add the
  Apache-2.0 `dbt-postgres` package to the existing pip layer if
  missing).
- **Docs + scope records**: MVP-SCOPE D6 updated (Postgres no longer
  deferred), `docs/ci.md` env table gains the warehouse connection row.

### Capabilities

#### New Capabilities

- `warehouse-config`: selecting and configuring the warehouse dbt
  builds against via environment, defaulting to the MVP DuckDB file and
  supporting server warehouses (Postgres proven) without project edits.

#### Modified Capabilities

- `dev-isolation`: the isolation requirement generalizes — the
  developer schema namespace is universal; the backing-file and
  write-lock guarantees are scoped to file-based warehouses, with
  schema-namespace isolation specified for server warehouses.

### Impact

- **Code**: `src/offtake/profiles.py` (type-aware rendering),
  `examples/sample_project/profiles.yml` (type switch), `runner/
  Dockerfile` + `airflow/Dockerfile` (adapter if missing), tests
  (render-only, no network, no DB connection).
- **Specs**: new `warehouse-config`, MODIFIED `dev-isolation`.
- **Unchanged**: job spec `version: 1`, CLI exit codes, D7 layout,
  compose defaults (DuckDB stays the default target), dbt state paths.
- **Sequences**: independent of `add-object-store-snapshots`; **both
  are prerequisites for `add-k8s-deployment`** (production smoke test
  builds against a Postgres fixture).
- **Out of scope**: other warehouse adapters (Snowflake/BigQuery/
  Databricks — the env contract is the extension point), connection
  pooling/secret managers (values/env passthrough only).
