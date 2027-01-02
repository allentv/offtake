# Design

## Context

`src/offtake/profiles.py` (243 lines) is the single chokepoint: `render_target`
decides file vs. server warehouse and hands off to `server_output()`, which
today is a **binary** dispatch (`databricks` or fall through to `postgres`),
each builder raising one `ProfileError` naming *every* unset required
variable. The type is validated once against `WAREHOUSE_TYPES`, so adding a
name to that tuple is what makes it selectable. Server outputs carry
connection fields only — no `path`, no `schema` (D1/D3) — and no `threads`.

`runner/Dockerfile` pins `dbt-oss==2.0.15`, a compiled `_core.abi3.so`.
Probing it (proposal table) confirmed all three adapters are compiled in and
load: `dbt debug` prints `Debugging adapter type: bigquery (remote)` and then
fails on the keyfile path, exactly as it does for the known-good Databricks
adapter. No image change is required.

## Goals / Non-Goals

**Goals:**

- `OFFTAKE_WAREHOUSE_TYPE` selects BigQuery, Redshift, or Snowflake with no
  edit to `profiles.yml`, configured entirely from environment.
- Incomplete configuration fails before any dbt command runs, naming every
  missing variable — the contract the existing three already hold.
- Existing renderings byte-identical; D7 state layout identical.

**Non-Goals:**

- OAuth, M2M, workload identity, or key rotation for any of the three —
  deferred alongside `add-databricks-warehouse`'s PAT deferral.
- Warehouse-specific dbt configuration (partitioning, clustering, retry,
  session settings): the connection block only.
- Installing or upgrading adapters, or touching the `dbt-oss` pin — verified
  unnecessary.
- Postgres remains as-is; no reordering or renaming of existing variables.

## Decisions

### D1: Per-type environment contract, reusing `OFFTAKE_DB_*` where the field exists

| type | required | optional | rendered fields |
| --- | --- | --- | --- |
| `bigquery` | `OFFTAKE_DB_PROJECT`, `OFFTAKE_DB_DATASET`, `OFFTAKE_DB_KEYFILE` | — | `method: service-account`, `project`, `dataset`, `keyfile` |
| `redshift` | `OFFTAKE_DB_HOST`, `_NAME`, `_USER`, `_PASSWORD` | `OFFTAKE_DB_PORT`, `OFFTAKE_DB_SSLMODE` | `host`, `port`, `dbname`, `user`, `password`, `sslmode` |
| `snowflake` | `OFFTAKE_DB_ACCOUNT`, `_WAREHOUSE`, `_NAME`, `_USER`, `_PASSWORD` | `OFFTAKE_DB_ROLE` | `account`, `warehouse`, `database`, `user`, `password`, `role` |

`OFFTAKE_DB_NAME` keeps its established "database-equivalent" meaning —
`dbname` for Postgres/Redshift, `catalog` for Databricks, `database` for
Snowflake — which is already how the existing contract reads. **Alternative:**
inventing `OFFTAKE_BQ_PROJECT`/`OFFTAKE_SF_ACCOUNT` per warehouse — rejected:
it doubles the variable surface and diverges from the Databricks precedent of
one `OFFTAKE_DB_*` family selected by type.

### D2: `server_output()` becomes a type → builder dispatch

Replace the binary fall-through with a mapping over the builders, leaving
`render_target` untouched so the chokepoint (D1 of the original design)
stays single. Each builder follows the existing shape verbatim — required-set
tuple, one `ProfileError` naming all missing variables, connection-only
return — so a reader who knows `postgres_output()` already knows the other
three.

### D3: BigQuery is service-account only

`method` is fixed to `service-account` with `keyfile` required. **Alternative:**
exposing `method` as configuration — rejected: every extra method multiplies
the fail-early matrix (a `method=oauth` profile needs a *different* required
set) and OAuth was deferred by the preceding change. The fixed method keeps
one required set per type, so "unset → error naming it" stays exact.

### D4: Feasibility is proven by probe, not by unit test

Tests stay deterministic and offline per AGENTS.md (no network, no dbt
binary): they assert the **rendered profile dict** and the fail-early error
text for each type. The adapter-load proof comes from an integration step
against the real image — `dbt debug --profiles-dir …` per type inside
`docker compose run --rm runner` — recorded as a task, never in `tests/`.

### D5: File budgets are watched, not pre-emptively split

`profiles.py` 243 → roughly 360 lines with three builders plus validation;
`tests/test_profiles.py` 335 → roughly 425 with the new cases. Both stay
under the 500-line budget, so no split now — but the builders move to a
sibling module *before* crossing if a fourth warehouse lands later, per
AGENTS.md.

### D6: The keyfile is a mount, not an environment variable

`OFFTAKE_DB_KEYFILE` names a path **inside the runner container**, so
compose and the chart must place the service-account JSON where the runner
sees it. This is the one new operational surface the change creates — it is
documented in `docs/install.md`/`docs/kubernetes.md` and wired in the
compose/chart plumbing tasks, rather than left for an operator to discover as a `Configuration Error: Keyfile … does not exist` at 2 a.m.

### D7: The stack profile template mirrors the chokepoint

`render_target` → `server_output()` is the chokepoint for the CLI/develop
paths, but every dbt run in the stack authenticates through the mounted
`examples/sample_project/profiles.yml` (compose D4 — the worker always
passes `--profiles-dir` there, and `write_profiles()` has no caller), so
the template's inline-if gates must cover the new types or
`OFFTAKE_WAREHOUSE_TYPE=bigquery` reaches dbt with `type` set and no
connection fields, dying at parse. The template grows the same per-type
gating it already has: `redshift` joins the shared connection fields,
`bigquery`/`snowflake` add their own, inactive fields rendering
inert-empty as its header documents — the `add-databricks-warehouse`
precedent, which edited this file the same way. **Alternative:**
generating the stack profile from the chokepoint at container start —
rejected: it replaces the reviewed, static, mount-only profile with
runtime state and re-opens the uploaded-project credential path compose D4
closed.

**Field-shape constraints (dbt1005):** dbt-oss 2.0.15 normalizes alternate
spellings of one profile field and rejects a profile carrying both — even
`""` — so the template, whose keys are structural YAML, may carry only one
spelling. Verified against the runner image, target by target:

- `dataset` ⇄ `schema` (bigquery): the template never emits `dataset`;
  BigQuery's dataset rides `schema` (`env_var('OFFTAKE_DB_DATASET')` when
  the type is `bigquery`). `dataset` + `schema` → dbt1005;
  `schema`-only loads (`Debugging adapter type: bigquery`).
- `database` ⇄ `dbname` (and `catalog`): a separate `database` key breaks
  *every* type tested — bigquery, redshift, and even postgres/databricks
  (guard regression caught by the template smoke) — so the template never
  emits `database`; Snowflake's database rides `dbname`, which dbt accepts
  for snowflake directly.

The chokepoint's dict still carries `dataset` and `database` as specified
and is never dbt-parsed (`write_profiles()` has no caller).

## Risks / Trade-offs

- [`OFFTAKE_DB_NAME` means three different things by type] → documented in
  the per-type docs rows; the type is chosen by one variable, so exactly one
  interpretation is ever active.
- [Secrets in environment (`_PASSWORD`, `_TOKEN`) reach the runner] →
  unchanged from today's contract; k8s already serves them from a Secret and
  compose from `.env`. Snowflake/Redshift join that path rather than adding
  a new one.
- [A profile renders but the adapter rejects it at connect time] → D4: every
  type gets a real `dbt debug` smoke against the image before the change
  calls itself done; the failure mode caught is exactly the one unit tests
  cannot reach.
- [Byte-identical regressions on the existing three] → the guard requirement
  pins it, and `tests/test_profiles.py` already asserts byte-identical
  rendering for the unset case — those assertions must keep passing
  unchanged. In the template (D7) that guard reads as *existing fields*
  byte-identical: the new-type fields join the inert-empty set exactly as
  databricks' fields did, and `tests/test_sample_profile.py` pins both
  halves.
- [Ports/sslmode defaults differ between Postgres and Redshift] → Redshift
  reuses the existing `DEFAULT_DB_PORT`/`DEFAULT_DB_SSLMODE` defaults; if an
  operator needs a non-default, `OFFTAKE_DB_PORT` already exists.

## Migration Plan

Pure addition behind one variable. Deploy is the normal image/config rollout;
`OFFTAKE_WAREHOUSE_TYPE` unset or set to an existing value behaves exactly
as before, so no migration step exists to skip. Rollback = revert the commit.

## Open Questions

None — the env-var names (D1), the BigQuery auth method (D3), and the
feasibility question (verified in the proposal) are all settled.
