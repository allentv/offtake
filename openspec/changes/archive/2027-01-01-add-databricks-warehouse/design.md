# Design

## Context

The renderer has a single chokepoint: `src/offtake/profiles.py`
`render_target`/`dev_workspace` emit the warehouse output, keyed off
`warehouse_type()` and `WAREHOUSE_TYPES = (duckdb, postgres)`; server-file
branches test `== POSTGRES_TYPE` directly. The sample profile
(`examples/sample_project/profiles.yml`) is a jinja inline-if per field,
with the inactive warehouse's fields rendering as inert empties — a shape
the postgres change verified by parse. `dev-isolation` already states the
general rule (server warehouses isolate by schema namespace, no backing
file).

Verified probe evidence (bare `dbt-oss==2.0.15` venv, 2027-01-01 — see
proposal Why): the adapter is compiled into `dbt/_core.abi3.so`, the
connector is bundled and performs real network I/O, `host` is the required
profile key (2.0 renamed it from `server_hostname`), the experimental gate
is not needed for `databricks`, and the upstream `dbt-databricks` wheel
cannot be co-installed (it drags `dbt-core==1.12.8` in beside `dbt-oss`).

## Goals / Non-Goals

**Goals:**

- A third env-selectable warehouse type with zero behavior change when
  unset (duckdb default) or set to `postgres`.
- One consistent connection-env contract across server warehouses.
- A repeatable, opt-in proof against a real Databricks account.

**Non-Goals:**

- BigQuery/Redshift/Snowflake selection (separate changes, same seam).
- OAuth/M2M Databricks auth, secret managers, warehouse browsing UX.
- Any change to the runner/airflow images unless the in-image verify
  contradicts the probes.

## Decisions

**D1 — Connection env contract: shared `OFFTAKE_DB_HOST`/`OFFTAKE_DB_NAME`
plus new `OFFTAKE_DB_TOKEN` and `OFFTAKE_DB_HTTP_PATH`.**
`NAME` maps to the profile's `catalog` (dbt's database-equivalent), `HOST`
to `host`, `TOKEN` to `token` (PAT), `HTTP_PATH` to `http_path`; required
set for `databricks` = all four. Alternatives: a full `OFFTAKE_DATABRICKS_*`
namespace (rejected — forks the contract per warehouse when host and
catalog scope are genuinely shared); mapping the token onto
`OFFTAKE_DB_PASSWORD` (rejected — there is no password in PAT auth, and a
misleading name is a support trap). Postgres keeps its exact existing
contract, including `OFFTAKE_DB_PORT`/`OFFTAKE_DB_SSLMODE`.

**D2 — One server-warehouse predicate instead of per-site `==` chains.**
Introduce `SERVER_WAREHOUSE_TYPES = (postgres, databricks)` and an
`is_server_warehouse()` helper; `warehouse_root`, `dev_workspace`, and
`render_target` branch on it. Rationale: the three existing `==
POSTGRES_TYPE` sites would each grow a second disjunct, and every future
adapter would touch them again. Rejected: keeping duckdb-vs-server as
`type != duckdb` implicit (rejected — the type table is already an
explicit allowlist, `warehouse_type()` rejects unknown types early).

**D3 — Sample profile: narrow `path` to duckdb, gate each warehouse's
fields on its own type.** The current `path` condition is
`!= 'postgres'`, which would hand databricks a file path; it becomes
`== 'duckdb'`. Postgres fields keep `== 'postgres'`; databricks fields get
`== 'databricks'`. Parse-verify all three types (and one invalid type) —
the inert-empty tolerance is re-proven per field set, not assumed.

**D4 — Verify-first, in this order: (1) hermetic render tests, (2) parse
inside the built runner image, (3) opt-in live smoke.** The unit gate
stays deterministic/no-network: render-only tests assert the emitted
profiles for every type and the fail-early paths (repo test policy).
The built `runner` image then runs `dbt parse` with
`OFFTAKE_WAREHOUSE_TYPE=databricks` (proves the image ships what the bare
venv showed). Only then the live smoke: `pipelines/databricks-smoke.sh`
gated on explicit env (`OFFTAKE_DATABRICKS_SMOKE=1` plus the four
connection vars) runs `dbt debug` and a one-model build against the
founder's free Databricks account — never part of `uv run pytest`, never
echoing credentials, never committed state.

**D5 — No image changes.** Adapter and connector are inside the pinned
`dbt-oss==2.0.15`; `DBT_ALLOW_EXPERIMENTAL_ADAPTERS=true` is already set
in both images and harmless for `databricks` (probes show no gate needed).
The parse-in-image task is the check that this holds; if it fails, the
image gains only what that task proves missing.

## Risks / Trade-offs

- [The bundled adapter diverges from upstream `dbt-databricks` (the binary
  carries divergence notes)] → the live smoke against a real account is
  the acceptance bar; file divergences hit during smoke as upstream issues,
  never patched locally.
- [Free/personal account ≠ enterprise Databricks (no OAuth M2M, no IPC,
  permissive defaults)] → smoke proves connectivity, parse, and a build —
  documented as such; enterprise auth is explicitly out of scope.
- [Engine-bundled connector versions drift from upstream releases] →
  `dbt-oss` is pinned (`OFFTAKE_DBT_VERSION`/image pin), so the effective
  connector version is frozen with it; upgrades ride the existing pin
  process.
- [Three-type inline-if profile grows error-prone] → parse-verification
  task covers every type; the profile stays the only place jinja type
  logic lives.
- [`profiles.py` 500-line budget] → 206 lines today, ~40 added; split the
  render module before crossing, never raise the budget.

## Migration Plan

Purely additive: unset env behaves byte-identically to today; rollback is
`OFFTAKE_WAREHOUSE_TYPE` back to `duckdb`/`postgres`. No artifact-layout
(D7) or state migration — the state-contract requirement already covers
server warehouses generically.

## Open Questions

- Whether the live smoke should also exercise `offtake ci build`
  state-selection against Databricks or stop at `dbt debug` + one build —
  **resolved 2027-01-01:** stopped at `dbt debug` + one-model build. The
  serverless warehouse connected and built without adapter divergence, and
  the spec's connection scenarios are satisfied; a `ci build` exercise adds
  nothing the state-contract tests don't already pin (tasks.md 3.2
  records the evidence).
