# Proposal

## Why

Developers cannot iterate on models without running a full build: there is no bounded way to compile one node or peek at its rows, and running local dbt against the shared warehouse file is unsafe (DuckDB is single-writer — one concurrent dev run can lock out everyone). This change carves out the ratified, bounded exception to the MVP's "remote execution" non-goal: server-side compile/preview/freshness where warehouse credentials never leave the stack.

## What Changes

- **Scope amendment (explicit, narrow):** MVP-SCOPE §4 lists "remote execution" as a non-goal. That non-goal stands for full builds/runs (Stage 3 thin-client was never ratified). This change amends it by ratifying **bounded remote execution for compile / preview / freshness only**: a single dbt invocation per request, hard-capped (selector allowlist, row limit, response size cap, stated timeout), returning a bounded JSON payload. Nothing else executes remotely — no builds, no runs, no arbitrary selections, no job definitions.
- **New endpoints:** `POST /api/develop/compile` and `POST /api/develop/preview` (plus `POST /api/develop/freshness`, cheap to include — same bounded-execution path). Execution happens inside the stack (the runner image, server-side process) with **stack-side** warehouse credentials; client-supplied credentials are never accepted or used.
- **Authorization:** both endpoints require an authenticated principal with the `developer` role at minimum (depends on `add-rbac`; session or machine credential from `add-login` / `add-machine-credentials`). Identity resolves to the caller's own dev workspace via the existing `OFFTAKE_DEV_USER` seam → `dev-<user>`, so preview output lands in — and is bounded by — the caller's personal workspace, never shared state (dev-isolation).
- **Safety contract:** selectors are validated and allowlisted against the parsed dbt manifest (node names only — no raw SQL, no arbitrary dbt selection grammar); stated timeouts; capped `limit`; response size cap; per-developer serialization so same-user requests never collide on their DuckDB file's single-writer lock. Structured dbt errors and the uniform `{"error":{"code","message"}}` envelope on failure paths.
- **CLI surface:** `offtake develop compile|preview --select <node>` as a thin HTTP caller of the same endpoints (prints the same JSON; exit codes follow the repo convention 0/1/2).
- **UI:** a `/develop` screen is explicitly a **follow-up change** — this change ships the contract (API + CLI) only; note recorded, no screen here.

## Capabilities

### New Capabilities

- `develop`: the bounded server-side develop loop — compile a node, preview its rows, refresh source freshness through the control-plane API under developer authorization, executed in-stack with stack-side credentials against the caller's own dev workspace, with stated bounds on what may execute and how much may return.

### Modified Capabilities

- (none — `dev-isolation`'s existing requirements already cover the per-developer workspace this loop reuses; no requirement text changes there)

## Impact

- **Code:** `src/offtake/webapi.py` (two/three new routes + bounded executor behind them), `src/offtake/cli.py` (`develop` subcommand group), compose wiring for `ui-api` (warehouse mount, scratch paths, dbt invocation), new small module for selector validation/bounds if it keeps webapi coherent.
- **APIs:** new `POST /api/develop/*` endpoints; all responses use the existing uniform error envelope; no existing endpoint changes.
- **Dependencies:** blocked on `add-rbac` (developer role), `add-machine-credentials` + `add-login` (credential verification). Reads the `OFFTAKE_DEV_USER`/`profiles.py` seam (unchanged).
- **Systems:** runner image (dbt-oss already present), DuckDB warehouse volumes (`volumes/warehouse/dev/<user>.duckdb`), sample project mount; future warehouses (e.g. `add-postgres-warehouse`) inherit stack-side credentials unchanged because credential location is a server-side facet, not part of these contracts.
- **Docs:** `docs/` note on the bounded-execution scope amendment; `MVP-SCOPE.md` §4 non-goal gets the explicit boundary statement.