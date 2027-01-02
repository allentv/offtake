# The control-plane UI

One page for the browser UI: the screens it shows, the routes behind the
proxy, the services that serve them, and the environment they read. Stack
topology: [architecture.md](architecture.md); job definitions:
[job-spec.md](job-spec.md).

## Screens

All screens are deep-linkable — refresh or share a URL and the same screen
reloads. Navigation is a persistent left nav (Orchestration → Jobs, Runs,
Approvals; Data sources; Settings → Notification settings, Environment
settings) with an area → list → detail breadcrumb — Settings is its own
area, last, with the two settings screens as siblings (Settings → screen
crumbs).

| Screen | Route | Served from |
|---|---|---|
| Login | `/login` | `GET /api/auth/methods` + `POST /api/auth/login` (outside the app shell — no nav, no breadcrumb; setup guidance when nothing is configured) |
| Device approval | `/devices/approve?request_id=…` | `GET /api/auth/device-requests/{request_id}` with approve/deny decisions (outside the app shell like Login — no nav, no breadcrumb; its own session guard sends signed-out openers to `/login?next=…` and back) |
| Jobs list | `/jobs` | `GET /api/jobs` + last run from `GET /api/runs` |
| Job detail | `/jobs/{name}` | job spec + `GET /api/runs?job={name}` |
| New job | `/jobs/new` | preset picker + job fields that validate the generated YAML live through `POST /api/jobs/validate` (presets from `GET /api/jobs/templates`); breadcrumb Orchestration → Jobs → New job; the flow ends at copying the YAML — no server write |
| Run history | `/runs` | `GET /api/runs` |
| Run detail | `/runs/{run_id}` | run, steps (every row selectable for its live log), node results, artifact links, and exactly one external link — the advanced/scheduler view |
| Approvals | `/approvals` | `GET /api/apply-requests` — pending table (job, run, requester, requested-at) with per-row Approve / Reject-with-reason actions POSTing to `/api/apply-requests/{run_id}/approve\|reject`; decided requests leave the list |
| Freshness | `/data-sources` | `GET /api/freshness` |
| Develop | `/develop[?node=…]` | exact-name node input plus explicit Compile / Preview / Freshness actions through `POST /api/develop/{compile,preview,freshness}` (endpoint rows below); breadcrumb Develop; dbt `ok: false` failures render as inline results, error envelopes as an error notice with Retry; one request per action at a time — editing inputs never executes |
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
(`{"error": {"code": "…", "message": "…"}}`; 401 without a session, 403
without the required permission, 404 route/job/run misses, 429 throttled
logins, 500 job-spec failures, 502 an unreachable Airflow).

Request and response **shapes** are published at
`GET /api/openapi.json` — generated from the same routes and Pydantic
models that serve traffic, so it cannot drift — with an interactive
page at `GET /api/docs` (local assets, no external fetches; `/docs/`
stays the dbt docs site). Both are public like health; the permission
table below stays authoritative for access control.

Every endpoint demands a permission: the minimum role that serves it
(`viewer` ⊂ `developer` ⊂ `admin`), or `exempt` for the public and
authentication routes that skip authorization. Unlisted routes default to
`admin` — the fail-closed rule, spelled out in
[authorization.md](authorization.md):

| Endpoint | Permission | Purpose |
|---|---|---|
| `GET /api/health` | exempt (public) | liveness probe (no session needed) |
| `GET /api/health/ready` | admin (fail-closed default) | readiness probe with per-dependency checks (artifact store, audit store, Airflow) → `ok` / `degraded` (200) or `unavailable` (503); admin-only, unlike the public liveness probe above ([observability.md](observability.md)) |
| `GET /api/version` | exempt (public) | stack version pin `{"dbt_version": <x.y.z>\|null}` (public like health — a pre-grant `offtake doctor` compares local dbt against it) |
| `GET /api/openapi.json` | exempt (public) | the generated OpenAPI contract — every route with request/response schemas and the shared error envelopes; structure only, never config values |
| `GET /api/docs` | exempt (public) | interactive documentation over that contract (served from local assets; `/docs/` remains the dbt docs site) |
| `GET /api/auth/session` | exempt (auth) | current session `{subject, method, roles}`; 401 envelope when signed out |
| `GET /api/auth/methods` | exempt (auth) | which sign-in methods are configured → `{"password": bool, "oidc": bool}` (presence only, no config values) |
| `POST /api/auth/login` | exempt (auth) | `{username, password}` → session cookie; 401 `invalid_credentials` (generic), 429 `throttled`, 400 `invalid_request` |
| `POST /api/auth/logout` | exempt (auth) | revoke the session and clear the cookie |
| `GET /api/auth/oidc/start` | exempt (auth) | 302 to the OIDC provider (PKCE); `?next=` where to land after sign-in |
| `GET /api/auth/oidc/callback` | exempt (auth) | provider redirect → 302 into the app carrying the session cookie, or 302 to `/login?error=…` with no session |
| `POST /api/auth/device-requests` | exempt (auth) | open a pending device registration `{device_id, public_key, label}` → 200 `{request_id, approval_url, device_id, label, fingerprint}`; public by design (the CLI has no session yet), throttled like login, 400 `invalid_request` for a malformed id/key/label |
| `GET /api/auth/device-requests/{request_id}` | exempt (auth) | one registration's status `pending`/`approved`/`denied`/`expired` (+ `subject` once approved); the unguessable id gates exactly this registration — label, fingerprint, subject, nothing else; 404 `not_found` for an unknown id |
| `POST /api/auth/device-requests/{request_id}/approve` | exempt (auth) + session | approve → 200 `{status, device_id, label, fingerprint, subject}`; upserts the grant bound to the *session* subject (a re-registration replaces its key and clears revocation) and audits `device.grant`; 401 `unauthorized` without a session, 404 unknown, 409 `already_decided` |
| `POST /api/auth/device-requests/{request_id}/deny` | exempt (auth) + session | deny → 200 `{"status": "denied", "device_id": …}`; same envelopes as approve; creates no grant and audits nothing |
| `GET /api/auth/devices` | exempt (auth) + session | the session subject's own grants, newest first; revoked grants stay listed so an owner can see why access stopped |
| `DELETE /api/auth/devices/{device_id}` | exempt (auth) + session | idempotent revoke → 200 `{"device_id": …, "revoked": true}` — own grant always, another subject's only as admin (403 otherwise), 404 unknown; audits `device.revoke` on the first transition only |
| `GET /api/jobs` | viewer | job specs parsed from `offtake.jobs.yml` |
| `POST /api/jobs/validate` | viewer (`read`) | validate a submitted spec with **no side effects** (no repo writes, no orchestrator calls, job file never read): body `{"yaml": "<string>"}` → 200 `{"valid": true, "version": 1, "project": "…", "jobs": [{"name", "schedule", "target", "apply"}]}` (one entry per job, defaults as parsed); 400 `invalid_job_spec` + `field` (the *first* offending path, e.g. `jobs[0].target`) and `problems` (ordered `[{"message", "field"}]` — every violation in document order, one entry each), 400 `invalid_yaml` + 1-based `line`/`column`, 400 `invalid_request` (body not JSON or `yaml` not a string) — all are additive keys on the standard envelope |
| `GET /api/jobs/templates[?preset=…]` | viewer (`read`) | scaffold YAML → `{"presets": {"nightly": "…", "manual": "…", "apply": "…"}}`; `?preset=` narrows to one preset, an unknown preset → 404 `not_found` naming it; serves literal templates, never reads or writes the job file |
| `GET /api/runs[?job=name]` | viewer | run history, newest first (proxied from Airflow's REST API) |
| `GET /api/runs/{run_id}` | viewer | one run |
| `POST /api/jobs/{name}/run` | developer (admin when the job is `apply: true`) | start a run → `{"run_id"}`; a gated apply (not `approval_exempt`) allocates its run id, persists the approval request first, and returns `{"run_id", "approval": "pending"}` |
| `POST /api/runs/{run_id}/rerun` | developer (admin for an apply run) | re-trigger the run's own job → `{"run_id"}`; a gated apply requests fresh approval like the trigger above |
| `GET /api/apply-requests[?status=…]` | viewer | approval requests, undecided (`pending`) by default; `status` ∈ `pending`/`approved`/`rejected`/`all` → `{"apply_requests": [{run_id, job, status, requester, requested_at, approver, decided_at, reason}]}`; records whose runs no longer exist are dropped; 400 `invalid_request` for an unknown status |
| `POST /api/apply-requests/{run_id}/approve` | admin | release a pending request → 200 record (`approved` + approver + decided_at); 404 `not_found` (no request, or the run vanished), 409 `already_decided`, 409 `run_not_awaiting` when the run already finished, 403 `separation_of_duties` when requester and approver are the same known identity; session-only (no machine credential scope maps) |
| `POST /api/apply-requests/{run_id}/reject` | admin | close a pending request with optional `{"reason": "…"}` → 200 record (`rejected` + reason); same envelopes as approve, except reject also closes a record whose run has finished — the run terminates without any dbt command executing |
| `GET /api/runs/{run_id}/results` | viewer | node results + step logs from the run snapshot (`results: null` when no snapshot yet) |
| `GET /api/runs/{run_id}/logs/{step}[?offset=N]` | viewer | **live** step log (proxied from Airflow with server-side credentials, latest attempt): 200 `{run_id, step, content, next_offset, truncated}` serving the byte window `[max(offset, end − 512 KiB), end)` — `offset` is a non-negative byte cursor (default 0), the 512 KiB cap and the field names are fixed contract constants, `next_offset` is always the log's absolute byte end (pass it back as `offset`), `truncated: true` marks that the cap skipped bytes the offset asked for; 400 `invalid_offset` for a non-integer/negative `offset`, 404 `not_found` for an unknown run or a step not in the run, **200 with empty `content`** for a step that has produced no output yet (live polling never flickers through an error), 502 `upstream_error` when Airflow is unreachable or answers 5xx, 405 `method_not_allowed` for any non-GET method |
| `GET /api/runs/{run_id}/artifacts/{name}` | viewer | `manifest.json` / `run_results.json` / `selection.json` download (allowlisted) |
| `POST /api/ci/runs` | developer (`run-dev`) | stage a delegated CI run `{v: 1, pr, command, select?, full_refresh?, skip_lint?, source: {data, sha256?}}` → 201 `{v, run_id, pr, schema, status}`; any validation failure is a 400 envelope that creates no run, a decoded source over 50 MiB is a 413 envelope |
| `GET /api/ci/runs/{run_id}` | viewer (`read`) | versioned status `{v, run_id, status, exit_code, pr, schema, queued_at, started_at, finished_at}`; `status` ∈ `queued`/`running`/`passed`/`failed`/`error`, `exit_code` null until terminal then 0/1/2; 404 envelope for unknown ids |
| `GET /api/ci/topology` | viewer (`read`) | `{runner_available, warehouse_reachable, heartbeat_at}` — runner available while the worker heartbeat is fresher than 30 s (3× the 10 s interval), warehouse flag from its last probe; `heartbeat_at` null when no worker has reported |
| `GET /api/freshness` | viewer | latest freshness snapshot + `produced_at` |
| `GET /api/lineage` | viewer | stripped lineage graph (newest run snapshot's `manifest.json`, else the artifact store's `prod` manifest); 404 envelope when neither exists |
| `GET /api/runs/{run_id}/blast-radius` | viewer | `{modified, downstream}` from the run's persisted `selection.json` + manifest closure; 404 envelope when the run recorded no selection |
| `GET /api/catalog` | viewer | newest persisted `catalog.json` — the `prod` environment's when one exists, else the most recent catalog of any other environment; 404 envelope when none exists or the file is unparseable |
| `GET /api/artifacts/{project}/{env}/{name}` | viewer (`read`) | `manifest.json` / `run_results.json` / `catalog.json` from the D7 layout `<root>/<project>/<env>/`; 404 envelope when absent, unreadable, or the name is not allowlisted |
| `POST /api/artifacts/{project}/{env}/{name}` | developer (`run-dev`) | persist a JSON object under `<root>/<project>/<env>/`; a `manifest.json` whose `metadata.project_name` does not match the project gets the 400 envelope with nothing written; 404 envelope for unknown names |
| `POST /api/develop/compile` | developer (`run-dev`) | compile one manifest node in-stack → 200 `{"ok": true, …, "compiled_sql", …}`; dbt errors → 200 `ok: false` + `errors`; 400 `invalid_request`/`invalid_selector`, 404 `not_found` with nothing executed, 413 `request_too_large`, 504 `execution_timeout` ([develop.md](develop.md)) |
| `POST /api/develop/preview` | developer (`run-dev`) | bounded read-only preview → rows / `row_count` / `truncated` under the 1 MiB response cap; `limit` 1–1000 (default 100); same envelope set as compile ([develop.md](develop.md)) |
| `POST /api/develop/freshness` | developer (`run-dev`) | source freshness, optionally one `select`ed source → 200 `{"ok": true, "results": [{"source", "status"}], …}`; same envelope set as compile ([develop.md](develop.md)) |
| `GET /api/environments` | admin (`settings`) | environment inventory (key, manifest/catalog presence, last-write time) + derived prod bootstrap status + deployment context (artifacts root, dev identity, retry default); 500 envelope when the store is unreadable — an `s3://` root needs `ListBucket` on the project prefix |
| `GET /api/alerts/channels` | admin (`settings`) | channel presence only — `{"slack": bool, "email": bool}` (booleans from the same env vars `offtake.alerts` reads; no secret ever serializes) |
| `POST /api/alerts/test` | admin (`settings`) | synchronous test send → `{"sent": {"slack": true}, "failed": {"email": "reason"}}`; 400 `unconfigured` envelope and nothing sent when no channel is configured |
| `GET /api/roles` | admin (`roles`) | every `{subject, role}` assignment |
| `PUT /api/roles/{subject}` | admin (`roles`) | set `{role: "viewer"\|"developer"\|"admin"}`; 400 `bad_request` for an unknown role, 409 `conflict` when it would remove the last admin |
| `DELETE /api/roles/{subject}` | admin (`roles`) | revoke an assignment (404 when the subject holds none); 409 `conflict` for the last admin |
| `GET /api/audit` | admin | the append-only audit trail — `{events, next_cursor}` newest first with `actor`, `action` (device lifecycle: `device.grant`, `device.revoke`), and `since` (RFC 3339, inclusive, AND-ed) filters, `limit` 1–500 (default 50), opaque `cursor` continuation; 400 `invalid_query` for a malformed filter/cursor/limit, 405 for a non-GET method, unknown parameters ignored; an empty trail → `{"events": [], "next_cursor": null}` |
| `GET /api/metrics` | admin (fail-closed default) | Prometheus text exposition of the fixed metric set, `text/plain; version=0.0.4` ([observability.md](observability.md)) |

Snapshot-backed reads (`results`, `artifacts/{name}`, `blast-radius`,
`freshness`, `lineage`, `catalog`) resolve from `$OFFTAKE_ARTIFACTS_ROOT` —
a filesystem root or an `s3://` prefix served over the object store (an
absent object is the usual 404/null envelope; an unreachable store is
`503 store_unavailable`, same envelope shape). Pre-cutover snapshots left
on the `volumes/artifacts` bind mount are not served — see the migration
note in [architecture.md](architecture.md).

The run detail screen's live log pane (spec: run-monitoring) sources that
logs endpoint: every step in the run's step list is selectable for its log
(selection still deep-links via `?step=`), and while the run is non-terminal
the pane re-requests on the shared 10 s refresh cadence with the previous
`next_offset` as `offset`, appending `content` (empty `content` is a no-op)
and replacing the buffer with an omission marker when `truncated` is true.
A terminal run loads once and stops requesting; an empty `content` renders
an empty state, 404 renders the empty state via `errorStatus`, and 502
renders the retryable error notice. Exactly one link leaves the control
plane on this screen — the advanced/scheduler view
(`/airflow/dags/{job}/grid?dag_run_id={run_id}`, `target="_blank"`,
`rel="noreferrer"`, opening the run in Airflow's own UI); steps, node
results, step logs, artifact downloads, blast radius, and rerun all stay
in-plane.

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

Log payloads (kept in sync with `tests/test_webapi_logs.py`) —
`GET /api/runs/{run_id}/logs/{step}`:

```json
{"run_id": "nightly__20261229T030000000000", "step": "build", "content": "line one\nline two\n", "next_offset": 18, "truncated": false}
```

`?offset=18` once the log grew by `"line three (new)\n"` (only the appended
bytes come back; unchanged content answers `content: ""` with the same
`next_offset`):

```json
{"run_id": "nightly__20261229T030000000000", "step": "build", "content": "line three (new)\n", "next_offset": 35, "truncated": false}
```

A log past the cap answers with its final 512 KiB and the marker:

```json
{"run_id": "nightly__20261229T030000000000", "step": "build", "content": "…final 512 KiB…", "next_offset": 2097152, "truncated": true}
```

CI and artifact-transport payloads (kept in sync with
`tests/test_webapi_ci.py` and `tests/test_webapi_artifacts_api.py`):

`POST /api/ci/runs` request:

```json
{"v": 1, "pr": 42, "command": "run", "select": "tag:ci", "full_refresh": false, "skip_lint": true,
 "source": {"data": "<base64-encoded gzip tar>"}}
```

response `201` (`run_id` is `ci_` + 24 hex; failures are the uniform error envelope and create no run):

```json
{"v": 1, "run_id": "ci_<24 hex>", "pr": 42, "schema": "offtake_ci_42", "status": "queued"}
```

`GET /api/ci/runs/{run_id}` (queued right after create; the worker replaces `run.json` through
`running` → `passed`/`failed`/`error` with `exit_code` 0/1/2 and fills the timestamps):

```json
{"v": 1, "run_id": "ci_<24 hex>", "status": "queued", "exit_code": null, "pr": 42,
 "schema": "offtake_ci_42", "queued_at": "2026-12-31T10:00:00+00:00", "started_at": null, "finished_at": null}
```

`GET /api/ci/topology`:

```json
{"runner_available": true, "warehouse_reachable": true, "heartbeat_at": "2026-12-31T12:00:00+00:00"}
```

`POST /api/artifacts/proj/prod/manifest.json` request (the `MANIFEST` fixture):

```json
{"metadata": {"project_name": "proj"}, "nodes": {"model.proj.orders": {"unique_id": "model.proj.orders"}}}
```

response `200` (a mismatched `metadata.project_name` gets the 400 envelope and writes nothing):

```json
{"project": "proj", "env": "prod", "name": "manifest.json", "written": true}
```

## Services and environment variables

Two pieces in `docker-compose.yml`:

- **`proxy`** (caddy:2-alpine) — mounts `web/dist` read-only at `/srv/dist`.
  Build the SPA before `docker compose up` (see below) or the root serves an
  empty directory.
- **`ui-api`** — the runner image with `python -m offtake.webapi`
  (a FastAPI app served by uvicorn, one worker, port 8081 inside the
  stack). It reads
  `offtake.jobs.yml` from the mounted project, serves run snapshots,
  lineage, freshness, and catalog from the artifact store
  (`$OFFTAKE_ARTIFACTS_ROOT` — `s3://offtake-artifacts` in compose),
  and serves operational state — approval records, CI staging, the D7
  artifact transport, and the role/device/credential/audit stores — from
  the same store root (`control-plane/` keys); it carries no coordination
  or state mount ([architecture.md](architecture.md)).

Environment as compose sets it on `ui-api`:

| Variable | Value in compose | Meaning |
|---|---|---|
| `OFFTAKE_PROJECT_DIR` | `/workspace/project` | directory holding `offtake.jobs.yml` (code default `.`) |
| `AIRFLOW_BASE_URL` | `http://airflow:8080/airflow` | Airflow REST base for the run-history proxy (code default `http://localhost:8080/airflow`, for host-side use) |
| `OFFTAKE_AIRFLOW_API_PASSWORD` | `${OFFTAKE_AIRFLOW_API_PASSWORD:-offtake}` | password of the fixed `offtake` REST user created at Airflow start — **server-side only**: the ui-api → Airflow proxy credential, never sent by clients or CI; `OFFTAKE_AIRFLOW_API_USER` defaults to `offtake` in code |
| `OFFTAKE_JOB_RETRIES` | `${OFFTAKE_JOB_RETRIES:-1}` | retry default displayed by the environments screen — the same override the DAGs read, so the screen never shows a different number than the orchestrator uses |
| `OFFTAKE_ARTIFACTS_ROOT` | `s3://offtake-artifacts` | artifact store root: the store the environments screen inventories **and** the source for run detail (results/logs), lineage, freshness, and catalog reads; `AWS_ENDPOINT_URL`/`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` point boto3 at RustFS. A filesystem path is also accepted (host-side runs default to `volumes/artifacts`); unreachable stores surface as `503 store_unavailable` |
| `OFFTAKE_SLACK_WEBHOOK_URL` / `OFFTAKE_ALERT_EMAIL` / `AIRFLOW__SMTP__*` | `${…:-}` passthrough | alert channel presence and test sends — the same env vars `offtake.alerts` reads ([alerting.md](alerting.md)) |
| `OFFTAKE_AUTH_USERS` | `${OFFTAKE_AUTH_USERS:-<dev verifier>}` | local password accounts as PBKDF2 verifier lines; the default is the documented `offtake`/`offtake` dev account ([authentication.md](authentication.md)) |
| `OFFTAKE_USERS_FILE` / `OFFTAKE_SESSION_TTL` | `${…:-}` / `${…:-86400}` | verifier-line file (merged with the env lines); session TTL in seconds |
| `OFFTAKE_OIDC_ISSUER` / `OFFTAKE_OIDC_CLIENT_ID` / `OFFTAKE_OIDC_CLIENT_SECRET` / `OFFTAKE_OIDC_SCOPES` / `OFFTAKE_OIDC_REDIRECT_URI` | `${…:-}` passthrough | OIDC single sign-on; empty = method not offered ([authentication.md](authentication.md)) |
| `OFFTAKE_BOOTSTRAP_ADMINS` | `${OFFTAKE_BOOTSTRAP_ADMINS:-offtake}` | comma-separated subjects seeded `admin` on first boot only — only while the role store is empty, so revocations stick across restarts ([authorization.md](authorization.md)) |
| `OFFTAKE_ROLES_FILE` / `OFFTAKE_DEVICES_FILE` / `OFFTAKE_CREDENTIALS_FILE` | not set — derived from `OFFTAKE_ARTIFACTS_ROOT` above (`control-plane/roles.json`, `devices.json`, `credentials.json`) | operational-state stores take their locations from the store root; set any of them only to override with an explicit path or `s3://` URI ([authorization.md](authorization.md)) |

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
