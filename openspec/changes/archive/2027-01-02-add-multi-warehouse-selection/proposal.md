# Proposal

## Why

`warehouse-config` today selects three warehouses from environment —
`duckdb` (default), `postgres`, and `databricks` — and the change that
added Databricks recorded what comes next in two places:
`design.md:33` "BigQuery/Redshift/Snowflake selection (separate changes,
same seam)" and `proposal.md:75` "Out of scope: BigQuery/Redshift (next, one
change each)". The seam it names already exists and is a single chokepoint
(`profiles.render_target` → `server_output()` → one `*_output()` builder per
type), so each remaining warehouse is the same shape of change.

These are also the warehouses the repo's stated direction calls out:
`add-databricks-warehouse` already covers the lakehouse; BigQuery, Redshift,
and Snowflake are the three cloud warehouses a self-hosted dbt alternative
must be able to build against before "production ready" means anything for
most operators.

**Feasibility is verified, not assumed.** The runner image ships
`dbt-oss==2.0.15` as a compiled `_core.abi3.so`, and probing it directly
shows all three adapters are already inside:

| adapter | hits in `_core.abi3.so` | `dbt debug` |
| --- | --- | --- |
| `bigquery` | 861 | `Debugging adapter type: bigquery (remote)` → `Configuration Error: Keyfile … does not exist` |
| `redshift` | 475 | reaches credentials stage |
| `snowflake` | 932 | reaches credentials stage |

(the same signal the known-working `databricks` adapter gives: 917 hits).
**The runner image needs no new adapter install** — the work is profile
rendering, environment contract, and fail-early validation.

## Scope note

`add-databricks-warehouse` planned **one change per warehouse**. This change
bundles all three instead: they share one seam, one validation path, one
contract to document, and the `warehouse-config` spec already holds one
requirement per warehouse inside a single capability. Splitting would mean
three proposals, three design passes, and three archives over code that
differs only in field names. Override by splitting into three changes if you
prefer the recorded sequencing.

## What Changes

- `OFFTAKE_WAREHOUSE_TYPE` accepts `bigquery`, `redshift`, and `snowflake`
  in addition to `duckdb`, `postgres`, and `databricks`, each rendered into
  the profile by the existing chokepoint. No *operator* ever edits a
  profile file: the stack-held `examples/sample_project/profiles.yml` —
  the one profile every dbt run authenticates with (compose D4) — gains
  the same per-type inline-if gates it already carries, following the
  `add-databricks-warehouse` precedent.
- The stack profile template gates the new types' fields exactly as it
  gates the existing ones (`redshift` joins the shared connection fields;
  `bigquery`/`snowflake` add their own), inactive fields rendering
  inert-empty per the template's documented contract, with mirrored
  coverage in `tests/test_sample_profile.py`.
- Each new type is configured purely from environment, following the
  established per-type variable set, and **any missing required variable
  fails before a build starts** with the standard configuration-error
  behavior (exit 2 on the CLI path) — the same fail-early contract the
  existing three require.
- `redshift` reuses the existing `OFFTAKE_DB_HOST`/`PORT`/`NAME`/`USER`/
  `PASSWORD`/`SSLMODE` connection contract wherever the two align; the types
  that need fields it does not have (`bigquery` project/dataset/keyfile,
  `snowflake` account/warehouse/role) get environment variables of their own,
  named in design.md.
- The D7 state contract is unchanged: a build against any of the three
  persists `manifest.json` / `run_results.json` / `catalog.json` under the
  same `<root>/<project>/<env>/` path, so state compare, catalog, and lineage
  behave identically regardless of warehouse type.
- DuckDB, Postgres, and Databricks rendering keeps every existing field
  byte-identical to today; the template's new-type fields render inert-empty
  on them (the same inert contract Databricks introduced).

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `warehouse-config` — three new requirements, one per warehouse, matching
  the file's existing organization (env selection + fail-early scenario each,
  plus an unchanged-warehouses guard), covering selection by environment,
  per-type rendered connection fields, and early failure on incomplete
  configuration.

## Impact

- **Code**: `src/offtake/profiles.py` (243 lines — three `*_output()`
  builders, `WAREHOUSE_TYPES`/`SERVER_WAREHOUSE_TYPES`, per-type required
  variable validation, and `server_output()` dispatch). Watch the 500-line
  budget: if it crosses, the builders split into a sibling module before it
  does, per AGENTS.md. The stack-held template
  `examples/sample_project/profiles.yml` gains the new types' gated fields
  (design D7), and `tests/test_sample_profile.py` mirrors them.
- **Runner**: **no image change** — adapters verified present. Only the
  `dbt debug`/smoke path is exercised per warehouse.
- **Configuration plumbing**: `docker-compose.yml` (pass `OFFTAKE_DB_*` to
  the runner/DAG), `charts/offtake/values.yaml` + templates (same, for k8s),
  and `docs/kubernetes.md` warehouse section.
- **Docs**: `docs/architecture.md`, `docs/ci.md`, `docs/install.md`,
  `docs/kubernetes.md`, `docs/migrate-from-dbcloud.md` — the five files that
  already document `OFFTAKE_WAREHOUSE_TYPE`.
- **Tests**: `tests/test_profiles.py` (335 lines) gains per-type rendering
  and fail-early cases, `tests/test_sample_profile.py` mirrors them at the
  template (D7); the same 500-line budget applies to both.
- **Out of scope**: OAuth/M2M and workload-identity auth for any of the three
  (explicitly deferred by `add-databricks-warehouse`), key rotation, and any
  warehouse-specific dbt config beyond the connection block (threads,
  partitions, retry) — connection selection only.
