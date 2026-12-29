# Tasks

## 1. Foundation (API service + SPA scaffold)

- [x] 1.1 Scaffold `web/`: Vite + React + TypeScript, committed `pnpm-lock.yaml`, Node + pnpm pinned via `mise.toml` (`node = "26"`, `pnpm = "12"`) and `engines`; react-router, @tanstack/react-table, Tailwind per design D6. Verify: `pnpm install --frozen-lockfile && pnpm build` produces `web/dist`, `pnpm test` runs (placeholder test OK at this step).
- [x] 1.2 Implement `src/offtake/webapi.py` (stdlib `ThreadingHTTPServer`, no new deps): routing, JSON error envelope, `GET /api/health`, `GET /api/jobs` served from `offtake.jobspec` (name, schedule, dbt args, freshness/docs_refresh, `apply`, environment label from target). Verify: new `tests/test_webapi.py` passes in-process (no network, no sockets bound on fixed ports) and `uv run pytest -q` stays green.
- [x] 1.3 Add the `ui-api` compose service (runner image, `python -m offtake.webapi`, project/dags mounts as needed) and Caddyfile `@api path /api /api/*` → `reverse_proxy ui-api:8081`; `/airflow` and `/docs` untouched. Verify: `docker compose config -q` exits 0 and `curl` against the running stack returns `/api/jobs` JSON (or, if deferred to 7.3, `docker compose config -q` only — state which).

## 2. Run data path (design D3/D4/D5)

- [x] 2.1 Extend the DAG render layer with a run-finalization snapshot step copying `target/run_results.json`, `manifest.json` (when present), `freshness.json` (freshness jobs), and step logs to `/workspace/artifacts/runs/<dag_id>/<run_id>/` — runs regardless of run outcome (success and failure). Unit tests: snapshot invoked on both paths, missing optional files tolerated. Verify: `uv run pytest` for the new/updated tests.
- [x] 2.2 Implement `GET /api/runs` (list, optional `job` filter) and `GET /api/runs/{run_id}` in `offtake.webapi`, proxying Airflow REST with the existing env/auth (`AIRFLOW_BASE_URL`, `OFFTAKE_AIRFLOW_API_USER`/`_PASSWORD`) and the D5 state→chip mapping in one function. Verify: mocked-HTTP unit tests cover URL, auth, and mapping of all four states (queued/running/success/failed → Queued/Running/Success/Error).
- [x] 2.3 Implement `POST /api/jobs/{name}/run` and `POST /api/runs/{run_id}/rerun` delegating to `AirflowAdapter.trigger` (rerun triggers the same job), returning the run id; unknown job → 404 with JSON error. Verify: unit tests with mocked adapter; 404 case covered.
- [x] 2.4 Implement `GET /api/runs/{run_id}/results` (node results + step logs from the 2.1 snapshot; snapshot absent → explicit `results: null` payload the UI renders as an empty state, not an error), `GET /api/runs/{run_id}/artifacts/{name}` (allowlisted `manifest.json`/`run_results.json` from the same snapshot; unknown name or missing file → 404 JSON — backs the run detail's artifact links), and `GET /api/freshness` (latest freshness snapshot + `produced_at`). Verify: unit tests for snapshot-hit, snapshot-miss, artifact-name allowlist/404, and malformed-JSON (log warning, never 500) paths.

## 3. App shell (spec: `app-shell`)

- [x] 3.1 Build `web/src/app/`: shell layout with persistent left nav (Orchestration → Jobs/Runs, Data sources), current-area highlight, area → list → detail breadcrumb, URL-per-screen routing (deep-link/refresh preserves screen), API client with error→notice+retry and empty→empty-state handling, StatusChip vocabulary module (Queued/Starting/Running/Success/Error/Cancelled), filter-chip toolbar + dense table primitives, environment display/filter per spec. Component tests for each app-shell scenario (nav from any screen, deep link, chip mapping incl. failed→Error, filter narrowing + count, backend-unreachable error notice, empty run history). Verify: `pnpm test` green.
- [x] 3.2 Switch Caddyfile `/` from the docs redirect to serving `web/dist` (bind mount or volume; keep `/docs`, `/airflow` byte-identical); add a nav link to `/docs/` so docs stay reachable. Verify: `docker compose config -q` exits 0; `bash`-level check that the Caddyfile still parses (`caddy validate` inside the image or via compose run).

## 4. Jobs screens (spec: `run-monitoring`)

- [x] 4.1 Jobs list screen: name, schedule (or "Manual only"), environment, last-run status chip, next run time; status + environment filter chips with removable-chip UX and visible count; run-now action calling `POST /api/jobs/{name}/run` and reflecting the new run in history. Component tests: rows render all columns, manual-only labeling, run-now triggers request and shows new Queued/Running run, filters narrow/restore. Verify: `pnpm test` green.
- [x] 4.2 Job detail screen: overview tiles (recent run counts/status), run history newest-first (status, trigger cause, start, duration), read-only configuration section equal to the job spec fields (schedule, dbt args, freshness/docs_refresh, `apply`). Component tests: history ordering, config matches fixture spec, freshness shown as enabled, apply job reads as apply. Verify: `pnpm test` green.

## 5. Runs screens (spec: `run-monitoring`)

- [x] 5.1 Run history screen: project-wide table (run identifier linked to its detail, job name, status chip, trigger cause, start time, duration) with job + status filter chips, sourced from `GET /api/runs`, paginated one page at a time (rows-per-page 10/20/30/50/75/100, default 20, range count, Previous/Next). Component tests: failed scheduled run shows Error chip, per-job filter narrows, empty state before any run, run row links to detail, pagination pages/clamps. Verify: `pnpm test` green.
- [x] 5.2 Run detail screen: status header (state, timings, rerun action → `POST /api/runs/{id}/rerun` linking to the new run), ordered step timeline with per-step state/duration, log viewer for the selected step (compact level+message default with WARN short labels and the envelope as hover detail, Full toggle for the raw highlighted log, truncation banner per dbt Cloud behavior), per-node results table with Success/Failure/Warning/Skipped facets and failure reason, artifact links (manifest/run_results), snapshot-miss renders the spec'd empty state. Component tests: failed-test scenario shows failing node + reason + viewable logs, all-green successful run, rerun starts new run, snapshot-miss empty state, compact/full log toggle. Verify: `pnpm test` green.

## 6. Freshness screen (spec: `freshness-reporting`)

- [x] 6.1 Freshness screen under Data sources: table of source name, `max_loaded_at`, age, warn/error thresholds, Pass/Warn/Error chips; `produced_at` snapshot timestamp displayed; empty state explaining how results are produced; Error row ↔ failed run and Warn row ↔ successful run consistency (against `GET /api/freshness` + run data). Component tests for pass/warn/error rows, snapshot timestamp, empty state, run-outcome consistency. Verify: `pnpm test` green.

## 7. Integration, docs, acceptance

- [x] 7.1 CI (`.woodpecker.yml`): Node build + `pnpm test` job for `web/` alongside the existing Python gate; pinned Node version matches `mise.toml`. Verify: job config valid; local `pnpm install --frozen-lockfile && pnpm test && pnpm build` exits 0.
- [x] 7.2 Docs: new `docs/ui.md` (screens, routes `/`, `/api/*`, services, env vars) linked from README/architecture service table; update `config/caddy` docs references to the new `/` route. Verify: no doc claims `/` still redirects to docs; env/service names match compose exactly.
- [x] 7.3 Stack acceptance against every scenario in the three specs: `docker compose up` → app loads at `/` (nav + breadcrumb), jobs list shows `nightly` with schedule, run-now starts a run, run detail shows steps/logs/node results with dbt Cloud state names, freshness screen shows Pass/Warn/Error rows with snapshot time after an opted-in run, API-down shows error notice with retry, empty states shown where spec'd. Record command + observed output per scenario. **Recorded in [acceptance-7.3.md](acceptance-7.3.md)** (all scenarios observed live; the failed-run propagation fix verified against raw Airflow state).
- [x] 7.4 Integration gate: `uv run pytest` (whole suite), `pnpm install --frozen-lockfile && pnpm test && pnpm build`, `docker compose config -q`, `openspec validate add-control-plane-ui --strict` all exit 0. (2026-12-29: ruff clean, 263 pytest, pyrefly 0 errors, 63 web tests, build OK, compose OK, strict validate OK.)

## Workflow follow-up

- Archive after review: `openspec archive add-control-plane-ui` — it is the
  only active change left (`add-scheduling-alerting` and
  `add-dev-isolation-prod-apply` are already archived).
