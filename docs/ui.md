# The control-plane UI

One page for the browser UI: the screens it shows, the routes behind the
proxy, the services that serve them, and the environment they read. Stack
topology: [architecture.md](architecture.md); job definitions:
[job-spec.md](job-spec.md).

## Screens

All screens are deep-linkable — refresh or share a URL and the same screen
reloads. Navigation is a persistent left nav (Orchestration → Jobs, Runs;
Data sources) with an area → list → detail breadcrumb.

| Screen | Route | Served from |
|---|---|---|
| Jobs list | `/jobs` | `GET /api/jobs` + last run from `GET /api/runs` |
| Job detail | `/jobs/{name}` | job spec + `GET /api/runs?job={name}` |
| Run history | `/runs` | `GET /api/runs` |
| Run detail | `/runs/{run_id}` | run, node results, step logs, artifact links |
| Freshness | `/data-sources` | `GET /api/freshness` |
| Lineage | `/lineage[?node=…&run=…]` | `GET /api/lineage`, run-scoped `GET /api/runs/{run_id}/blast-radius`, overlay from `GET /api/runs/{run_id}/results` |
| Catalog | `/catalog[/{unique_id}]` | `GET /api/catalog` |
| Docs site | `/docs/` | static files (not part of the SPA) |

Run states render with dbt Cloud's status names — Queued, Starting, Running,
Success, Error, Cancelled — mapped once in `offtake.webapi` (D5) and once in
`web/src/app/StatusChip.tsx`.

## Routes behind the proxy

Caddy (`config/caddy/Caddyfile`) stays the single entrypoint on host port
`8080`:

| Path | Served by |
|---|---|
| `/` | `web/dist` — the SPA; unknown paths fall back to `index.html` |
| `/api/*` | `ui-api` service (`reverse_proxy ui-api:8081`) |
| `/airflow/*`, `/airflow` | Airflow webserver |
| `/docs/*`, `/docs` | generated docs under `volumes/docs/` |

The API is JSON with a uniform error envelope
(`{"error": {"code": "…", "message": "…"}}`; 404 route/job/run misses,
500 job-spec failures, 502 an unreachable Airflow):

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | liveness probe |
| `GET /api/jobs` | job specs parsed from `offtake.jobs.yml` |
| `GET /api/runs[?job=name]` | run history, newest first (proxied from Airflow's REST API) |
| `GET /api/runs/{run_id}` | one run |
| `POST /api/jobs/{name}/run` | start a run → `{"run_id"}` |
| `POST /api/runs/{run_id}/rerun` | re-trigger the run's own job → `{"run_id"}` |
| `GET /api/runs/{run_id}/results` | node results + step logs from the run snapshot (`results: null` when no snapshot yet) |
| `GET /api/runs/{run_id}/artifacts/{name}` | `manifest.json` / `run_results.json` download (allowlisted) |
| `GET /api/freshness` | latest freshness snapshot + `produced_at` |
| `GET /api/lineage` | stripped lineage graph (newest run snapshot's `manifest.json`, else the artifact store's `prod` manifest); 404 envelope when neither exists |
| `GET /api/runs/{run_id}/blast-radius` | `{modified, downstream}` from the run's persisted `selection.json` + manifest closure; 404 envelope when the run recorded no selection |
| `GET /api/catalog` | newest persisted `catalog.json` — the `prod` environment's when one exists, else the most recent catalog of any other environment; 404 envelope when none exists or the file is unparseable |

Example payloads (kept in sync with `tests/test_webapi_lineage.py`):

`GET /api/lineage`:

```json
{"nodes": [{"id": "model.proj.orders", "resource_type": "model", "name": "orders", "path": "models/orders.sql", "materialization": "table", "description": "Order facts."}],
 "edges": [["source.proj.raw.orders", "model.proj.orders"], ["model.proj.orders", "model.proj.customers"]]}
```

`GET /api/runs/{run_id}/blast-radius`:

```json
{"modified": ["model.proj.orders"], "downstream": ["model.proj.customers", "exposure.proj.dashboard"]}
```

## Services and environment variables

Two pieces in `docker-compose.yml`:

- **`proxy`** (caddy:2-alpine) — mounts `web/dist` read-only at `/srv/dist`.
  Build the SPA before `docker compose up` (see below) or the root serves an
  empty directory.
- **`ui-api`** — the runner image with `python -m offtake.webapi`
  (stdlib-only HTTP server, port 8081 inside the stack). It reads
  `offtake.jobs.yml` from the mounted project and run snapshots from
  `/workspace/artifacts`.

Environment as compose sets it on `ui-api`:

| Variable | Value in compose | Meaning |
|---|---|---|
| `OFFTAKE_PROJECT_DIR` | `/workspace/project` | directory holding `offtake.jobs.yml` (code default `.`) |
| `AIRFLOW_BASE_URL` | `http://airflow:8080/airflow` | Airflow REST base for the run-history proxy (code default `http://localhost:8080/airflow`, for host-side use) |
| `OFFTAKE_AIRFLOW_API_PASSWORD` | `${OFFTAKE_AIRFLOW_API_PASSWORD:-offtake}` | password of the fixed `offtake` REST user created at Airflow start; `OFFTAKE_AIRFLOW_API_USER` defaults to `offtake` in code |

## Local development

```bash
mise install                                # node 26 + pnpm 12 (mise.toml)
cd web && pnpm install && cd ..             # lockfile committed

# terminal 1 — control-plane API against the sample project:
OFFTAKE_PROJECT_DIR=examples/sample_project uv run python -m offtake.webapi

# terminal 2 — Vite dev server; /api proxies to localhost:8081:
cd web && pnpm dev
```

Gates (what CI's `web` job runs, `.woodpecker.yml`):

```bash
cd web
mise exec -- pnpm install --frozen-lockfile   # reproducible install
mise exec -- pnpm test                        # vitest (jsdom + Testing Library)
mise exec -- pnpm build                       # tsc --noEmit + vite build → dist/
```

The Node major in CI matches `mise.toml` (`node = "26"`), pnpm `pnpm = "12"`.
