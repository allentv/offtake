# Design

## Context

Motivation and screen inventory are in proposal.md (Why) and the two dbt
Cloud UI research reports it draws on. What shapes this design:

- There is no server process in the stack today — only the CLI, the
  Airflow webserver, and static docs behind the Caddy proxy
  (`config/caddy/Caddyfile`: `/airflow`, `/docs`, `/` → docs redirect).
- The data the UI needs already exists or is about to: job specs
  (`offtake.jobs.yml`, parsed by `offtake.jobspec`), run state/history
  (Airflow REST API, basic-auth service user from `add-scheduling-alerting`),
  artifacts under the D7 layout, and per-run dbt output in the mounted
  project's `target/`.
- Repo constraints (AGENTS.md): Python ≥ 3.11, stdlib-first, only runtime
  dep PyYAML, compose-only MVP, `uv run pytest` as the gate; a Node build
  step is newly introduced by the user-approved React+Vite stack.
- Depends on `add-scheduling-alerting` (adapter, booted stack) — its
  acceptance (6.2) and this change's build-out can proceed in either order
  once its code lands (it has).

## Goals / Non-Goals

**Goals:**

- Every monitoring screen spec'd in the proposal works end-to-end against
  the compose stack with zero manual data massaging.
- dbt Cloud parity at the interaction level: same nav hierarchy, status
  vocabulary, table/filter patterns — a switcher shouldn't need a tutorial.
- The API layer adds no new Python runtime dependencies.

**Non-Goals:**

- Pixel-perfect visual clone of dbt Cloud (layout/IA/nav parity, not
  screenshot fidelity).
- Catalog/resource explorer, lineage graph, settings & notification
  screens, auth/login — recorded in the proposal as follow-up changes.
- Multi-project/account hierarchy; the MVP is single-project compose.
- Editing job specs from the UI (read-only; spec changes stay in git).

## Decisions

### D1: Static SPA + thin Python API, both behind the existing Caddy proxy

`web/` (React + Vite + TypeScript) builds to static files served by Caddy
at `/`; a new `ui-api` compose service exposes JSON at `/api/*` via a Caddy
`reverse_proxy`. `/airflow` and `/docs` routes are untouched; the existing
`/` → `/docs` redirect is replaced by the app shell (docs move to their
current path being reachable via nav).

- **Why:** one origin (no CORS), no new Python web framework — the API is a
  stdlib `ThreadingHTTPServer` JSON layer on top of `offtake.jobspec` and
  the Airflow REST client; auth is a follow-up.
- **Alternative rejected:** serving the SPA from FastAPI/uvicorn — adds a
  heavy dependency tree for serving files Caddy already serves better.

### D2: The API service reuses the runner image

`ui-api` runs `python -m offtake.webapi` from the existing runner image
(same build as `runner`/`rustfs-init`, which already ship the offtake
package). No third image to build or pin.

### D3: Endpoints mirror the screens, not the database

- `GET /api/jobs` — job specs parsed via `offtake.jobspec` (name, schedule,
  dbt args, freshness/docs_refresh, the `apply` marker, environment label).
  The environment label derives from the job's target: job-spec validation
  guarantees `target: prod` ⇔ `apply: true`, so apply jobs are the prod
  environment and everything else is dev/CI.
- `GET /api/runs?job=` / `GET /api/runs/{run_id}` — run list/detail
  proxied from Airflow's REST API (`/api/v1/dags/.../dagRuns`), states
  mapped per D5. The `OrchestratorAdapter` protocol is **not** extended:
  `list_runs` is a UI-read concern, implemented beside the existing
  trigger/status helpers in `orchestrators/airflow.py` (same env/auth), so
  the adapter contract and the future Dagster adapter stay untouched.
- `POST /api/jobs/{name}/run` and `POST /api/runs/{run_id}/rerun` —
  delegate to `AirflowAdapter.trigger` (rerun = trigger of the same job);
  the returned run id is the response body.
- `GET /api/runs/{run_id}/results` — per-node dbt results and step logs
  from the snapshot described in D4.
- `GET /api/runs/{run_id}/artifacts/{name}` — serves one snapshot artifact
  (`manifest.json` / `run_results.json`, allowlisted names only) as a
  download; this is what the run detail's artifact links (run-monitoring
  spec) point at, read from the same D4 snapshot.
- `GET /api/freshness` — latest `freshness.json` snapshot with its
  produced-at timestamp (D4).

### D4: Each run snapshots its own artifacts at completion

`target/` in the mounted project is overwritten by every run, so run detail
and freshness screens need per-run copies. The DAG render layer (owned by
`add-scheduling-alerting`, extended additively here) gains a finalization
step that copies `target/run_results.json`, `manifest.json` (when present),
`freshness.json` (freshness jobs), and the step logs to
`/workspace/artifacts/runs/<dag_id>/<run_id>/` — the existing bind mount,
no new one. That path is the local artifacts volume, independent of
`OFFTAKE_ARTIFACTS_ROOT`, which the airflow service now points at
`s3://offtake-artifacts` (the apply feature wired the object-store env in).
Runs whose snapshot is missing (pre-upgrade runs) degrade to
run detail without the node-results table (empty-state per app-shell spec),
never an error.

- **Why a copy step over reading `target/` directly:** `target/` is
  last-writer-wins and shared across concurrent runs; snapshots make run
  history immutable and cheap to serve.
- **Alternative rejected:** pushing snapshots to the S3 artifact store.
  AWS creds *are* now wired into the airflow service (the apply feature
  reversed that omission), but snapshots stay on the bind mount anyway:
  per-run bulk copies belong beside the run logs, the D7 store stays
  reserved for the state keys CI and apply compare against, and an
  unpruned per-run copy stream would grow the object store.

### D5: State mapping and vocabulary live in one module

`offtake.webapi` maps adapter states → dbt Cloud chips in one function:
queued→Queued, running→Running, success→Success, failed→Error. Starting and
Cancelled exist in the chip vocabulary (spec'd) but appear only when the
orchestrator reports a distinguishable state; no UI-side guessing.

### D6: Frontend structure mirrors the nav

`web/src` is organized as `app/` (shell, router, api client, chip/table
primitives), `features/jobs/`, `features/runs/`, `features/freshness/` —
one folder per spec capability, so the spec boundaries and code boundaries
coincide. Routing: `react-router` with URL-per-screen (deep-link requirement
in `app-shell`); dense tables via `@tanstack/react-table`; styling with
Tailwind + small local primitives for chips/tabs/empty states — no
screenshot-pixel design system.

### D7: Node toolchain is pinned and CI-local

`web/package.json` + `pnpm-lock.yaml` committed; Node (26 LTS) and pnpm
pinned via `mise.toml` (`node = "26"`, `pnpm = "12"`) and `engines`;
CI gains a `web` build job producing `web/dist` (Caddy bind-mounts it). The
Python test gate stays `uv run pytest`; frontend gets its own
`pnpm test`-scoped checks (component/logic tests only — no e2e suite in this
change).

### D8: Log viewer reads compact first, raw on demand

Airflow's per-line envelope (`[timestamp] {file:line} LEVEL -`) consumed
~40% of the viewer width. The default view splits each line into a
line-number gutter, a level column, and the message — both leading columns
sized in `ch` to the log's widest entry, so short logs carry no slack
(envelope moves to the row's hover title; `WARNING` shortens to `WARN`;
blank lines show no number); a Full toggle restores the verbatim,
severity-highlighted log. One tokenizer serves both modes — no
log-highlighting dependency.

## Risks / Trade-offs

- [Airflow REST coupling: list/history calls target the pinned 2.10.5 API]
  → all calls sit in one module beside `trigger`/`status`; a 3.x bump
  touches that layer only.
- [Artifact snapshots grow on disk without pruning] → MVP accepts it
  (volume is disposable); a retention sweep is a recorded follow-up, not
  spec'd behavior.
- [No auth: `/` now exposes run history on the proxy port] → same exposure
  class as the Airflow UI already bound there; login is an explicitly
  deferred change (user decision, recorded in proposal).
- [Concurrent runs of one job interleave `target/` before the snapshot
  step] → snapshot reads immediately at run finalization; residual race is
  the same one the runner image already has today, accepted for compose MVP.
- [Research snapshot (Dec 2026) vs dbt Cloud drift] → parity is at
  IA/vocabulary level, which is stable; cosmetic drift is accepted.
- [Node build adds CI time] → pinned version, cached lockfile install;
  failure mode is a red build, not a broken deploy artifact.

## Migration Plan

Additive: new `web/`, `offtake.webapi`, one compose service, Caddyfile route
changes (`/` serves the app; `/docs` and `/airflow` unchanged). Rollback =
revert Caddyfile + remove `ui-api` service; nothing existing reads the new
endpoints. Job spec v1, CLI exit codes, and D7 layout untouched.

## Open Questions

- Whether `/` should keep a redirect to docs until the app shell ships
  (tasks sequence the Caddyfile switch with the first screens landing —
  settled there, behavior-compatible either way).
