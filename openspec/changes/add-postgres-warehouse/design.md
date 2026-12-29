# Design

## Context

Two profile mechanisms exist and must stay aligned: the **project's
jinja `profiles.yml`** (the live path — `--profiles-dir` defaults to the
project dir, `src/offtake/cli.py:52`, and the sample renders everything
from `env_var` fallbacks) and **`profiles.py`'s `render_target`** — the
documented "single chokepoint (D1)" holding the canonical output shape,
exercised by unit/property tests. Dev identity is already env-based and
type-agnostic: `apply_dev_identity` derives `OFFTAKE_DEV_SCHEMA`
(`dbt_<user>`) and `OFFTAKE_DEV_PATH`; CI schema (`offtake_ci_<pr>`) is
already schema-only. Sample models contain no DuckDB-specific SQL
(verified: no `read_parquet`/`list_value`/dialect functions in
`examples/sample_project/models/`), and both images `pip install
dbt-oss` (adapter set must be verified). The `dev-isolation` spec is
file-shaped: "developer-specific backing database file", "warehouse
write lock". Production direction: warehouses are separate deployments
from the control plane; the k8s chart consumes this contract via env.

## Goals / Non-Goals

**Goals:**

- A production deployment can point dbt at an operator-run Postgres by
  setting environment — no profile edits, no Offtake code edits.
- DuckDB behavior byte-identical when the new env is unset (compose,
  existing tests, existing docs untouched).
- One env contract shared by both mechanisms; isolation guarantees
  restated per warehouse type without weakening the DuckDB ones.

**Non-Goals:**

- Shipping or operating a warehouse (external by direction).
- Additional adapters (Snowflake/BigQuery/Databricks) — `OFFTAKE_
  WAREHOUSE_TYPE` is the extension point; each adapter is its own
  future change when asked.
- Connection pooling, secret managers, dbt `--target` overrides beyond
  dev/CI/prod, changing job spec `version: 1` or D7.

## Decisions

**D1 — The env contract is the single source of truth.**
`OFFTAKE_WAREHOUSE_TYPE` (`duckdb` default | `postgres`) +
`OFFTAKE_DB_HOST/PORT/NAME/USER/PASSWORD/SSLMODE`. The sample profile
consumes it via jinja (`{% if %}` over the type, `env_var` for
connection fields); `profiles.py` consumes the same names when rendering
outputs. Neither mechanism knows the other; both honor one contract —
that is what keeps them from becoming two conventions.

**D2 — DuckDB stays the default; postgres is opt-in.** Unset type →
identical profile to today (backward compatibility is a spec scenario,
not an accident). Type set but a required connection var missing →
fail before the build with the variable named (CLI exit 2 path).

**D3 — Isolation model per type.** Server warehouse: schema-only —
the existing derived `OFFTAKE_DEV_SCHEMA` (`dbt_<user>`) and
`OFFTAKE_CI_SCHEMA` are already correct; the profile simply must not
emit a `path:` field (dbt rejects unknown fields for a target type).
File warehouse: unchanged file + schema. `render_target`/
`dev_workspace` branch on type; `warehouse_root`/`ensure_workspace_dir`
become no-ops for server types (no directory to own).

**D4 — Spec strategy: generalize, never weaken.** `dev-isolation`'s
first requirement MODIFIED: schema namespace universal, backing file +
write lock scoped to file warehouses; the two original scenarios stay
verbatim (scoped to DuckDB), one server-warehouse scenario added. The
other three dev-isolation requirements are type-agnostic already and
untouched. `warehouse-config` (new) owns selection + state-contract
parity; the D7 persistence requirement is deliberately repeated there
so the contract is explicit for server builds.

**D5 — Adapter provisioning is a verify-first task.** Both images run
`pip install dbt-oss`; whether the Postgres adapter is in that bundle
is an image-build check (`dbt --version`). If absent, add
`dbt-postgres` (Apache-2.0) to the same pip layer — flagged in the
proposal's impact either way, never assumed.

**D6 — Verification stays hermetic.** Profile rendering is testable
without a database: render assertions per type (duckdb output
byte-identical to fixture; postgres output fields exact; missing var →
error), property tests extended over the type dimension. Warehouse
connectivity is NOT unit-tested (no network rule); the live proof is
`dbt parse`/`build` against a Postgres fixture in the k8s change's
smoke test, plus an optional apply-phase single-container check.

## Risks / Trade-offs

- [jinja `{% if %}` complexity in the sample profile] → the profile is
  a documented template users copy; keep the conditional block small
  (type + connection fields), test its rendering directly.
- [dbt-oss adapter bundle unknown until image build] → D5 makes it the
  first task; worst case is one pip line in two Dockerfiles.
- [dev-isolation spec edit could read as loosening] → delta keeps both
  original scenarios verbatim and only scopes file language to file
  warehouses (D4).
- [users' own profiles are unaffected by design] → documented: real
  projects keep authoring their own `profiles.yml`; this contract
  matters for the sample and for Offtake-rendered workspaces.

## Migration Plan

Purely additive: unset env = today's behavior, so no migration for
compose or existing projects. Rollback = unset the env.

## Open Questions

None.
