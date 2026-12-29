# Proposal

## Why

Debugging a run still forces a context switch: step logs only appear in the
control plane after the run-finalization snapshot copies them off disk
(`webapi._read_step_logs` reads the snapshot's `logs/` directory), so during a
live run — exactly when logs matter most — the log pane is empty and the only
way to read a task's log is the Airflow webserver UI. The run detail screen
should be the single pane for run debugging: steps, node results, full logs,
artifacts, and blast radius, all served through `ui-api` with its existing
server-side orchestrator credentials.

## What Changes

- New read endpoint `GET /api/runs/{run_id}/logs/{step}[?offset=N]` on
  `ui-api` that proxies Airflow's REST log endpoint
  (`GET /api/v1/dags/{dag_id}/dagRuns/{run_id}/taskInstances/{step}/logs/{try}`)
  using the same basic-auth credentials and `AIRFLOW_BASE_URL` the run-history
  proxy already uses — credentials stay server-side, never in the response.
- Bounded responses: a per-response size cap with an explicit truncation
  marker when the server must skip ahead of the requested offset (state
  limits: cap and marker are fixed contract constants).
- Simple polling contract: since-offset (byte offset) — the client passes the
  `offset` it already holds and receives only new bytes; unchanged content
  returns an empty `content` with the same offset. No ETag plumbing through
  the JSON-only stdlib handler.
- Error envelope behavior: unknown run / unknown step / no log yet →
  standard `404` `not_found` envelope; Airflow unreachable or Airflow 5xx →
  `502` `upstream_error` envelope; non-GET → `405`. Same uniform
  `{"error": {"code", "message"}}` shape as the rest of the API.
- Run detail screen: the step-log viewer sources the new endpoint, polling on
  the shared run refresh cadence while the run is non-terminal and loading
  once when it is terminal. The Airflow webserver is demoted to a single
  "Advanced → scheduler UI" external link on run detail; every diagnostic
  flow (steps, node results, full logs, artifact downloads, blast radius)
  stays inside the control plane.
- Log access inherits authorization: the endpoint is gated at the `viewer`
  role by the shared authorization gate introduced by the in-flight
  `add-rbac` change (dependency; server resolves role fresh per request).
- Honest mechanism: no streaming. The repo's Airflow client
  (`orchestrators/airflow.py:_api_request`) performs buffered
  `urlopen(...).read()` calls with a 10 s timeout, and Airflow's log endpoint
  is buffered HTTP (`full_content` / continuation `token`, no SSE or
  WebSocket) — so live viewing is specified as polling, not streaming.
- `GET /api/runs/{run_id}/results` semantics are explicitly preserved
  (including `results: null` before a snapshot exists and the post-snapshot
  `logs` map); the new endpoint does not change it.

## Capabilities

### New Capabilities

(none — this extends run detail behavior already owned by `run-monitoring`)

### Modified Capabilities

- `run-monitoring`: adds the live step-log proxy contract (path, offset
  polling, size cap + truncation marker, 404/502 envelopes, viewer authz),
  pins the existing `GET /api/runs/{run_id}/results` contract so the new log
  source does not erode it, and demotes the Airflow UI to an advanced
  external link on run detail.

## Impact

- `src/offtake/webapi.py` — new route + handler (5-segment
  `/api/runs/{id}/logs/{step}`), offset parsing, cap/truncation logic,
  404/502 envelope mapping.
- `src/offtake/orchestrators/airflow.py` — small authenticated log-fetch
  helper beside `_api_request` (same env/auth; text/JSON response handling).
- `web/src/features/runs/RunDetail.tsx` — log pane switches to the new
  endpoint with offset-based polling; step rows become selectable whenever a
  step exists; "Advanced → scheduler UI" external link.
- `docs/ui.md` — endpoint table and run-detail screen documentation.
- Tests: `tests/test_webapi_*` for the new route (caps, offset, envelopes,
  method guard), `web/src/features/runs/RunDetail.test.tsx` for polling,
  truncation marker, and the demoted link.
- Dependencies: `add-rbac` (viewer gate on ui-api reads; this change only
  states the requirement and assumes the gate exists). No overlap with
  `add-login`, `add-mcp-server`, or the CI-run changes — those wrap or feed
  contracts this change defines but do not duplicate them.