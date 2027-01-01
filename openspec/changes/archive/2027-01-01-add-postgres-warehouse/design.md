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
`OFFTAKE_DB_HOST/PORT/NAME/USER/PASSWORD/SSLMODE` (HOST/NAME/USER/
PASSWORD required when postgres; PORT/SSLMODE default `5432`/`prefer`).
Neither mechanism knows the other; both honor one contract — that is
what keeps them from becoming two conventions.

*Amended during apply (empirical):* dbt-oss 2.0.15 parses `profiles.yml`
as **YAML first** and only renders `{{ }}` inside already-quoted string
values — `{% set %}`/`{% if %}` statements are impossible in the file
(verified: dbt1013 at the tag line), and `outputs:` cannot itself be an
expression. The sample therefore switches per field with inline-if
expressions (`{{ v if type == 'postgres' else '' }}`), keeping the same
target names so an explicit `--target prod` still selects the switched
output; the inactive warehouse's fields render as inert empties, which
dbt-oss tolerates on the active target type (probed by parse). Required
connection vars sit in the taken branch only, so they are evaluated —
and fail naming the variable — exactly when postgres is selected.

**D2 — DuckDB stays the default; postgres is opt-in.** Unset type →
identical profile to today (backward compatibility is a spec scenario,
not an accident). Type set but a required connection var missing →
fail before the build with the variable named (CLI exit 2 path).

**D3 — Isolation model per type.** Server warehouse: schema-only —
the existing derived `OFFTAKE_DEV_SCHEMA` (`dbt_<user>`) and
`OFFTAKE_CI_SCHEMA` are already correct; the renderer emits no `path:`
field and the sample renders `path` empty on postgres. (Original claim
that dbt *rejects* unknown fields per target type is false for
dbt-oss 2.0.15 — probed; the omission is a design guarantee, not a
parser requirement.) File warehouse: unchanged file + schema.
`render_target`/`dev_workspace` branch on type; `warehouse_root`
returns empty and `ensure_workspace_dir` receives no path for server
types (no directory to own).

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
is an image-build check — never assumed. *Verified outcome:* the
adapter **is** bundled in dbt-oss 2.0.15 but gated experimental
(`DBT_ALLOW_EXPERIMENTAL_ADAPTERS=true`, now `ENV` in both images) and
its driver links libpq (runner installs `libpq5`; the airflow base
already ships it). The literal fallback — pip-installing PyPI
`dbt-postgres` — would have been wrong: it requires `dbt-core<2.0`, a
conflicting stack next to dbt-oss.

**D6 — Verification stays hermetic.** Profile rendering is testable
without a database: render assertions per type (duckdb output
byte-identical to fixture; postgres output fields exact; missing var →
error), property tests extended over the type dimension. Warehouse
connectivity is NOT unit-tested (no network rule); the live proof is
`dbt parse`/`build` against a Postgres fixture in the k8s change's
smoke test, plus an optional apply-phase single-container check.

## Risks / Trade-offs

- [inline-if repetition across the sample profile's fields] → the
  profile is a documented template users copy; the switch is one
  commented expression shape repeated per field, and the hermetic
  render tests (`tests/test_sample_profile.py`) pin every env
  combination without dbt.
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
