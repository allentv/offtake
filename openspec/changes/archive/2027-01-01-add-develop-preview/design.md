# Design

## Context

- `webapi.py` is a stdlib `ThreadingHTTPServer`; routing is the pure `route_request(method, target)` function, every failure returns the uniform `{"error":{"code","message"}}` envelope, and `ApiHandler` currently never reads request bodies. Adding `/api/develop/*` means extending that seam (body parsing) without breaking the socket-free in-process tests.
- The `ui-api` service already runs the **runner image** (`runner/Dockerfile`: python:3.12-slim + `dbt-oss` + the offtake CLI), so the stack's runner container is where the API process lives. It currently mounts the project `:ro`, artifacts `:ro`, and no warehouse.
- Dev isolation (archived `add-dev-isolation-prod-apply`, D1) renders the dev workspace from one env var: `OFFTAKE_DEV_USER` → schema `dbt_<user>` + file `<warehouse root>/dev/<user>.duckdb`, with `profiles.render_target` as the single chokepoint — a dev-identity run cannot reach the prod path. `profiles.apply_dev_identity` / `ensure_workspace_dir` already derive `OFFTAKE_DEV_PATH`/`OFFTAKE_DEV_SCHEMA`.
- **DuckDB single-writer reality (motivation):** the shared warehouse file admits exactly one writer; a local `dbt` pointed at it can lock every other dev run out (and dev-isolation exists precisely because per-developer *files* are required, not just namespaces). That is why the develop loop executes server-side in the stack and always under the caller's own workspace — never against the shared file.
- In-flight dependencies: `add-rbac` (identity→roles, resolved fresh per request), `add-login` (sessions), `add-machine-credentials` (scoped machine credentials), `add-dev-proxy` (device-signed local proxy + documented endpoint precedence `--endpoint` > `OFFTAKE_ENDPOINT` > proxy socket; it explicitly names this change as the Stage-2 compile/preview owner).
- Ratified scope amendment (see proposal): bounded remote execution for compile/preview/freshness only, relative to MVP-SCOPE §4's remote-execution non-goal.

## Goals / Non-Goals

**Goals:**

- Two (plus freshness) API contracts implemented over the existing routing/error-envelope seam, with every bound (timeouts, caps, allowlist) enforced server-side regardless of caller.
- One dbt invocation per validated request, run as a child process in the ui-api container with an env derived per request — never by mutating the threaded server's `os.environ`.
- Identity → dev workspace through the existing `OFFTAKE_DEV_USER` chokepoint, so the prod/shared warehouse file is structurally unreachable from these endpoints.

**Non-Goals:**

- Any remote build/run surface (Stage 3, never ratified) — no `/api/develop/build`, no job triggering, no selection expressions.
- A `/develop` UI screen (follow-up change; this change ships API + CLI contracts only).
- Persisting preview/freshness output to the artifact store (results are returned, not snapshotted).
- Dev workspace lifecycle/GC (inherits the accepted dev-isolation trade-off).

## Decisions

### D1: The ui-api container executes dbt as a child process (argv, no shell)

The API process spawns `dbt` directly in its own container — the runner image already ships `dbt-oss`. Arguments are passed as an argv list (`subprocess` with `shell=False`), so no user text ever reaches a shell; the request schema accepts only `select`/`limit`, and the selector must be an exact manifest node name matching `^[A-Za-z_][A-Za-z0-9_.-]*$` (≤ 256 chars, enforced before any spawn) — SQL and selection expressions (`tag:x+`, `state:modified+`) fail shape validation with `invalid_selector` and never reach dbt.

- **Rejected:** `docker compose run runner …` per request — needs the Docker socket in the API container (a privilege-escalation surface larger than the feature), plus container-start latency per preview.
- **Rejected:** triggering Airflow DAGs — that is build/run territory with exactly the semantics this change forbids, and it serializes on pools.

Per-request invocation: `dbt compile --select <node>` / `dbt show --select <node> --limit N --output json` / `dbt source freshness [--select <src>]`, with `--target-path`/`--log-path` pointed at a per-request scratch dir under `/tmp/develop/<request-id>` so the project mount can stay read-only and concurrent requests never share `target/`.

### D2: Manifest-validated allowlist before any node execution

Shape validation first (400 `invalid_selector` / 413 `request_too_large`), then `dbt parse` into the scratch dir (bounded, warehouse-free) and an exact-name lookup in the resulting manifest: miss → 404 `not_found` with the selected node never compiled; hit → the compile/show/freshness invocation. Parsing is the cost of the "resolve before executing" contract; a mtime-keyed cache of the parse result (invalidated whenever any project file changes) removes it from the steady-state path if profiling justifies it — correctness does not depend on the cache.

- **Rejected:** validating against the persisted artifact-store manifest — it is stale between builds and would 404 freshly added nodes, breaking the dev loop's purpose.

### D3: Per-request identity env, computed — never mutated into the server process

The authenticated principal's name (session subject, machine-credential subject, or device-grant subject) is sanitized with `profiles.sanitize_identifier` and becomes `OFFTAKE_DEV_USER` **only in the child's environment**, derived via `profiles.render_target`/`apply_dev_identity` and passed as an env dict: `child_env = os.environ | {OFFTAKE_DEV_USER: user, OFFTAKE_DEV_PATH: …, OFFTAKE_DEV_SCHEMA: …}`. The workspace dir is created idempotently (`ensure_workspace_dir`). Because the identity is always present, the D1 chokepoint renders only the dev target — the shared/prod file is unreachable. The threaded server never writes `os.environ`, so concurrent requests for different identities cannot race on it.

### D4: Bounds enforced around the spawn: timeouts, caps, serialization

- Timeouts: compile 60 s, preview 120 s, freshness 120 s — enforced with `subprocess` timeout plus process-group kill (`start_new_session=True`, SIGTERM then SIGKILL) so a hung dbt/warehouse client cannot outlive the bound; expiry → 504 `execution_timeout`.
- Serialization: a global semaphore (default 2 slots, `OFFTAKE_DEVELOP_SLOTS`-tunable) **and** a per-identity lock; a same-user request waits inside its own timeout window, which is what prevents two previews from contending on that user's single-writer DuckDB file. Different identities hold different locks and run in parallel (dev-isolation scenario).
- Caps: request body read at most 64 KiB at the handler (413 `request_too_large`); `limit` coerced to int in 1…1000 (default 100, else 400 `invalid_limit`); preview rows serialized and dropped from the tail until the payload fits 1 MiB, with `truncated: true` and `row_count` = rows actually returned.
- dbt's own failures (compile errors, query errors, freshness errors) are parsed from dbt's JSON output / `run_results.json` in the scratch dir and returned as `200 {"ok": false, "errors": [...]}` — dbt outcomes are data; the error envelope is reserved for validation, auth, timeout, and internal failures (mirrors how `_read_results` treats malformed artifacts as data, not 500s).

### D5: Integration points in webapi.py

- `_route` gains three branches; `ApiHandler._dispatch` reads the body once when `Content-Length` is present (rejecting over-cap before buffering the whole thing) and passes it to `route_request` as a new optional keyword — the function stays pure and in-process testable.
- Authentication/authorization is consumed, not owned: the handler resolves the request identity through the seam `add-rbac`/`add-login`/`add-dev-proxy` land (single helper), checks `developer`+ via the rbac resolver **per request**, and maps failures to 401/403 envelopes. Task ordering puts develop-route work after that seam exists; until then the routes are unreachable in practice (auth middleware denies unauthenticated traffic).
- Response helpers reuse `Json`/`_error`; new code shapes (payload with `ok`/`errors`) live in one module (e.g. `src/offtake/develop.py`) so `webapi.py` keeps its routing-only character: request validation, the bounded executor (D1–D4), and the dbt-output adapter are all there, webapi only routes and authenticates.

### D6: Compose wiring

`ui-api` gains the warehouse mount (`./volumes/warehouse:/workspace/warehouse`, rw — only ever `dev/<user>.duckdb` paths are reachable through the D3 env), `OFFTAKE_DUCKDB_PATH`, and the object-store env if freshness/compile need nothing beyond the file (they don't today). Project and artifact mounts stay `:ro`. The runner and airflow services are untouched; the change is one service's environment.

### D7: CLI as a thin caller

`offtake develop compile|preview` group in `cli.py`: build the same JSON body, resolve the endpoint through `add-dev-proxy`'s documented precedence (`--endpoint` flag → `OFFTAKE_ENDPOINT` → local proxy socket → none), POST, print the response body verbatim, exit 0 (`ok: true`) / 1 (`ok: false`) / 2 (any error envelope, no endpoint, or transport failure). It performs **no** local dbt invocation — the entire point is that warehouse credentials stay server-side — so `main()`'s existing `apply_dev_identity` prelude is inert for this group.

## Risks / Trade-offs

- [dbt wants to write in the project dir (e.g. `logs/`, `.user.yml`) and the mount is `:ro`] → target/log paths are redirected by flags; a task verifies `compile`, `show`, and `source freshness` all succeed read-only against the sample project. If dbt insists on a project-dir write, the fallback is a per-request scratch copy of the project — decided then, not now.
- [dbt's `show --output json` payload shape is version-sensitive] → parsing is isolated in one adapter function exercised by contract tests pinned to the runner image's `dbt-oss`; the API JSON shape is fixed regardless of dbt's internal layout.
- [Parse-before-execute adds latency to first requests] → bounded by the same timeouts; mtime-keyed parse cache available without spec changes.
- [Same-user previews serialize] → accepted: it *is* the single-writer safety property; timeout window bounds the wait, and the failure mode is `execution_timeout`, never a lock error.
- [Dependencies land in other changes] → routes are dead until `add-rbac`'s resolver seam exists; tasks are ordered after it, and nothing here re-implements auth.
- [Preview exposes row data to anyone with `developer`] → data visible is what that developer could already build in their own workspace; role gate + fresh resolution is the control; no cross-workspace reads exist.

## Migration Plan

Purely additive: new routes, one new subcommand group, one service's compose env. Deploy = rebuild/restart `ui-api` (`docker compose up -d ui-api`); rollback = revert the routes and compose entry — no state, no schema, no persisted artifacts are introduced.

## Open Questions

- Default slot count (2) and whether the parse cache earns its complexity: tune from observed latency after the contract tests pass; neither affects the specs or task breakdown.
- Whether `/develop` (follow-up UI change) wants a streaming or single-shot response: out of scope here; the shipped contract is single-shot JSON.