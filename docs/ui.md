# The control-plane UI

One page for the browser UI: the screens it shows, the routes behind the
proxy, the services that serve them, and the environment they read. Stack
topology: [architecture.md](architecture.md); job definitions:
[job-spec.md](job-spec.md).

## Screens

All screens are deep-linkable — refresh or share a URL and the same screen
reloads. Navigation is a persistent left nav (Orchestration → Jobs, Runs;
Data sources; Settings → Notification settings, Environment settings) with
an area → list → detail breadcrumb — Settings is its own area, last, with
the two settings screens as siblings (Settings → screen crumbs).

| Screen | Route | Served from |
|---|---|---|
| Login | `/login` | `GET /api/auth/methods` + `POST /api/auth/login` (outside the app shell — no nav, no breadcrumb; setup guidance when nothing is configured) |
| Jobs list | `/jobs` | `GET /api/jobs` + last run from `GET /api/runs` |
| Job detail | `/jobs/{name}` | job spec + `GET /api/runs?job={name}` |
| Run history | `/runs` | `GET /api/runs` |
| Run detail | `/runs/{run_id}` | run, node results, step logs, artifact links |
| Freshness | `/data-sources` | `GET /api/freshness` |
| Lineage | `/lineage[?node=…&run=…]` | `GET /api/lineage`, run-scoped `GET /api/runs/{run_id}/blast-radius`, overlay from `GET /api/runs/{run_id}/results` |
| Catalog | `/catalog[/{unique_id}]` | `GET /api/catalog` |
| Settings → Notification settings | `/settings/notifications` | `GET /api/alerts/channels` + `POST /api/alerts/test` |
| Settings → Environment settings | `/settings/environments` | `GET /api/environments` + job matrix joined from `GET /api/jobs` |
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
(`{"error": {"code": "…", "message": "…"}}`; 401 without a session, 404
route/job/run misses, 429 throttled logins, 500 job-spec failures, 502 an
unreachable Airflow):

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | liveness probe (public — no session needed) |
| `GET /api/version` | stack version pin `{"dbt_version": <x.y.z>\|null}` (public like health — a pre-grant `offtake doctor` compares local dbt against it) |
| `GET /api/auth/session` | current session `{subject, method}`; 401 envelope when signed out |
| `GET /api/auth/methods` | which sign-in methods are configured → `{"password": bool, "oidc": bool}` (presence only, no config values) |
| `POST /api/auth/login` | `{username, password}` → session cookie; 401 `invalid_credentials` (generic), 429 `throttled`, 400 `invalid_request` |
| `POST /api/auth/logout` | revoke the session and clear the cookie |
| `GET /api/auth/oidc/start` | 302 to the OIDC provider (PKCE); `?next=` where to land after sign-in |
| `GET /api/auth/oidc/callback` | provider redirect → 302 into the app carrying the session cookie, or 302 to `/login?error=…` with no session |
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
| `GET /api/environments` | environment inventory (key, manifest/catalog presence, last-write time) + derived prod bootstrap status + deployment context (artifacts root, dev identity, retry default); 500 envelope when the store is unreadable — an `s3://` root needs `ListBucket` on the project prefix |
| `GET /api/alerts/channels` | channel presence only — `{"slack": bool, "email": bool}` (booleans from the same env vars `offtake.alerts` reads; no secret ever serializes) |
| `POST /api/alerts/test` | synchronous test send → `{"sent": {"slack": true}, "failed": {"email": "reason"}}`; 400 `unconfigured` envelope and nothing sent when no channel is configured |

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
| `OFFTAKE_JOB_RETRIES` | `${OFFTAKE_JOB_RETRIES:-1}` | retry default displayed by the environments screen — the same override the DAGs read, so the screen never shows a different number than the orchestrator uses |
| `OFFTAKE_ARTIFACTS_ROOT` | `/workspace/artifacts` | artifact store root the environments screen inventories — the bind-mount D7 store (code default `volumes/artifacts` resolves nowhere inside the container) |
| `OFFTAKE_SLACK_WEBHOOK_URL` / `OFFTAKE_ALERT_EMAIL` / `AIRFLOW__SMTP__*` | `${…:-}` passthrough | alert channel presence and test sends — the same env vars `offtake.alerts` reads ([alerting.md](alerting.md)) |
| `OFFTAKE_AUTH_USERS` | `${OFFTAKE_AUTH_USERS:-<dev verifier>}` | local password accounts as PBKDF2 verifier lines; the default is the documented `offtake`/`offtake` dev account ([authentication.md](authentication.md)) |
| `OFFTAKE_USERS_FILE` / `OFFTAKE_SESSION_TTL` | `${…:-}` / `${…:-86400}` | verifier-line file (merged with the env lines); session TTL in seconds |
| `OFFTAKE_OIDC_ISSUER` / `OFFTAKE_OIDC_CLIENT_ID` / `OFFTAKE_OIDC_CLIENT_SECRET` / `OFFTAKE_OIDC_SCOPES` / `OFFTAKE_OIDC_REDIRECT_URI` | `${…:-}` passthrough | OIDC single sign-on; empty = method not offered ([authentication.md](authentication.md)) |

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
