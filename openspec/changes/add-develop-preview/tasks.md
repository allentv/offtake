# Tasks

## 1. Request validation and the allowlist (new `src/offtake/develop.py`)

- [ ] 1.1 Implement request-body validation: JSON body required; only `select`/`limit` fields accepted (anything else → 400 `invalid_request`); selector matches `^[A-Za-z_][A-Za-z0-9_.-]*$`, ≤256 chars (else 400 `invalid_selector`); body over 64 KiB rejected with 413 `request_too_large`; `limit` coerced to int in 1…1000 default 100 (else 400 `invalid_limit`) — verify with unit tests covering every rejection path asserting no execution callback is invoked
- [ ] 1.2 Implement manifest allowlist resolution: `dbt parse` into a per-request scratch dir, exact-name lookup for compile/preview nodes and freshness source names, miss → 404 `not_found` with the node never compiled — verify with a unit test that an unknown-but-well-formed name returns the 404 envelope without spawning the compile/show step
- [ ] 1.3 Keep new test modules under the 500-line budget enforced by `tests/test_file_lengths.py` — verify by running that test after the new files land

## 2. Bounded executor and dbt output adapters

- [ ] 2.1 Implement the executor: argv-list spawn (no shell), per-request scratch `--target-path`/`--log-path`, child env derived via `profiles.render_target`/`apply_dev_identity` from the caller identity without mutating the server's `os.environ`, workspace dir ensured idempotently — verify with a test using a stub `dbt` script that asserts the child env carries `OFFTAKE_DEV_USER`/`OFFTAKE_DEV_PATH`/`OFFTAKE_DEV_SCHEMA` for the right identity
- [ ] 2.2 Enforce bounds: compile 60 s / preview 120 s / freshness 120 s timeouts with process-group kill → 504 `execution_timeout`; global slot semaphore (default 2, `OFFTAKE_DEVELOP_SLOTS`) plus per-identity lock so same-user requests serialize — verify with tests: a stub dbt that sleeps past the timeout returns the 504 envelope and leaves no child process, and two same-user calls never overlap
- [ ] 2.3 Implement the dbt-output adapters: compile errors → `errors:[{node,message}]`, `dbt show --output json` → rows/`row_count`/`limit`, freshness results → `[{source,status}]`, all under `ok:false` for dbt-reported failures — verify with contract tests against the runner image's pinned `dbt-oss` (this is where `dbt show --output json` availability and shape are confirmed; adapt the adapter, not the API shape)
- [ ] 2.4 Implement the 1 MiB response byte cap: drop row tail until the serialized payload fits, set `truncated: true`, `row_count` = rows returned — verify with a unit test using wide rows asserting payload size ≤ 1 MiB and both flags correct

## 3. API routes, auth seam, and stack wiring

- [ ] 3.1 Read request bodies in `ApiHandler._dispatch` (reject over-cap before buffering) and extend `route_request` with an optional body parameter; add `POST /api/develop/compile`, `/api/develop/preview`, `/api/develop/freshness` branches with method checks (non-POST → 405 envelope) — verify with in-process `route_request` tests, no socket
- [ ] 3.2 Gate every `/api/develop/*` call through the identity/role seam landed by `add-rbac`/`add-login`/`add-dev-proxy` (resolve fresh per request): no identity → 401 envelope, role below `developer` → 403 `forbidden` with no execution — verify with tests covering viewer-denied and role-change-applies-next-request; order this task after those changes land
- [ ] 3.3 Wire compose: `ui-api` gains `./volumes/warehouse:/workspace/warehouse` (rw) and `OFFTAKE_DUCKDB_PATH`, project/artifacts mounts stay `:ro` — verify `docker compose config` renders the service with the new env/mount and that nothing else changed
- [ ] 3.4 Verify the read-only project-mount risk from design D1 in the running container: `compile`, `show`, and `source freshness` all succeed with the project mounted `:ro` (target/log redirected to scratch) — verify by running each against `examples/sample_project` in the `ui-api` image; if dbt insists on a project-dir write, apply the design's documented fallback before proceeding
- [ ] 3.5 Document the scope amendment where it lives: MVP-SCOPE §4's remote-execution non-goal gains the explicit "compile/preview/freshness bounded exception" boundary, and the API docs list the three endpoints with their caps/timeouts — verify the documented command/endpoints work as written

## 4. CLI surface

- [ ] 4.1 Add `offtake develop compile|preview --select <node> [--limit <n>]` as thin HTTP callers: endpoint resolution per `add-dev-proxy` precedence (`--endpoint` → `OFFTAKE_ENDPOINT` → proxy socket → none), print response JSON verbatim, exit 0 `ok:true` / 1 `ok:false` / 2 any error envelope or missing endpoint — verify with tests covering all three exit codes and the no-endpoint configuration failure on stderr
- [ ] 4.2 Confirm the `develop` group performs no local dbt invocation (credentials stay server-side) — verify by asserting no `dbt` subprocess is spawned for the group in the CLI tests, and document the subcommands alongside the existing CLI reference

## 5. Integration verification

- [ ] 5.1 End-to-end in the compose stack: with an authenticated `developer` identity, run compile, preview (with default and explicit limit), and freshness through the API and the CLI against `examples/sample_project` — verify responses carry `environment: dev-<user>`, compiled SQL, rows within caps, and durations
- [ ] 5.2 Safety checks end-to-end: an unauthorized/viewer credential gets 401/403 with no execution; a selection expression and SQL text each get 400 `invalid_selector`; two concurrent same-user previews serialize with no DuckDB lock error; the warehouse file's relations and the artifact store are unchanged after a preview — verify each observation directly in the running stack
- [ ] 5.3 Run the repo gate (`mise run check`: ruff, pytest, pyrefly) on a clean tree — verify exit 0

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied, then verify the archived result (the `develop` capability's Purpose and requirements land in `openspec/specs/develop/`).
- The `/develop` screen and any job-scaffolding tie-in are separate follow-up changes; file them after this change archives.