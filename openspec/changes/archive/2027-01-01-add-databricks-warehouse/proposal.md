# Proposal

## Why

Databricks shops are exactly the customers this project wants to serve, and
MVP-SCOPE D6 committed to "one change each" for post-Postgres adapters — but
nobody had verified what `dbt-oss` 2.0.15 can actually do. Verification on
2027-01-01 (bare `dbt-oss==2.0.15` venv, no other packages) collapsed the
risk:

- the compiled engine **ships a Databricks adapter** — databricks-specific
  macros and `dbt-databricks` divergence notes live inside
  `dbt/_core.abi3.so`;
- a `type: databricks` profile **passes config validation** (2.0 requires
  `host`, not the 1.x `server_hostname`);
- `dbt debug` drove the **bundled connector to a real TCP connect**
  (`error connecting: host=fake-host.databricks.com port=443 … EOF`) — no
  driver to install;
- the upstream `dbt-databricks` wheel is **not** a viable path: it requires
  `dbt-core<2.0`, and a resolver dry-run shows co-install pulls
  `dbt-core==1.12.8` in beside `dbt-oss` — two engines, one image.

What is missing is only Offtake's own seam: `profiles.py` renders
duckdb/postgres only, `WAREHOUSE_TYPES` rejects `databricks` before any
build starts, and the sample profile's type switch has no databricks branch.

## What Changes

- **`databricks` joins the env-selected warehouse types**: with
  `OFFTAKE_WAREHOUSE_TYPE=databricks`, the renderer and the sample profile
  emit a Databricks output from the `OFFTAKE_DB_*` connection contract
  (host, catalog, http path, PAT token), covering dev, CI, and prod targets.
  Unknown or incomplete configuration fails before a build exactly as today
  (exit 2 path unchanged).
- **Server-warehouse branching generalized in the renderer**: `warehouse_root`
  / `dev_workspace` currently branch on `== POSTGRES_TYPE`; a server-warehouse
  predicate gives Databricks the schema-only dev isolation the `dev-isolation`
  spec already states as the general rule.
- **Sample profile gains the databricks branch** — the inline-if-per-field
  pattern already verified for postgres, parse-verified for the new branch
  (inactive types render inert empties).
- **No image change** expected: adapter and connector are bundled in
  `dbt-oss` and the experimental gate is already set — verify-first, add
  nothing if confirmed in the built runner image.
- **Opt-in live smoke against a real Databricks account** (founder's
  free/personal account): a script, never the unit gate — it needs network
  and credentials; deterministic tests stay render-only per repo policy.
- **Docs + scope records**: `docs/ci.md` / `docs/install.md` env tables,
  README warehouse row ("Databricks et al. after" → shipped), MVP-SCOPE D6.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `warehouse-config`: type selection by environment gains `databricks` with
  its connection contract; the server-warehouse state and isolation
  requirements apply to it unchanged.

## Impact

- **Code**: `src/offtake/profiles.py` (type table, server-warehouse
  predicate, `databricks_output`), `examples/sample_project/profiles.yml`
  (type switch), new opt-in smoke script, render-only tests.
- **Specs**: MODIFIED `warehouse-config`.
- **Unchanged**: job spec `version: 1`, CLI exit codes, D7 artifact layout,
  compose defaults (DuckDB stays the default), the postgres env contract,
  `dev-isolation` (its server-warehouse rule already covers any non-file
  warehouse).
- **Sequences**: independent of the queued changes; closes the "Databricks
  et al. after" gap flagged in the README comparison table.
- **Out of scope**: BigQuery/Redshift (next, one change each), OAuth/M2M
  auth patterns (PAT only), Unity Catalog features beyond what dbt renders,
  non-SQL warehouses (spark clusters), secret managers (env passthrough
  only).
