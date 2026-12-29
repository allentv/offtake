# Design

## Context

- `ui-api` (`src/offtake/webapi.py`) is a stdlib JSON router: `route_request`
  returns `(status, payload)` and `ApiHandler` serializes one JSON body — no
  response headers beyond Content-Type/Length/Disposition. Errors funnel
  through `ApiError` plus a `route_request`-level net that already maps
  `urllib.error.URLError`/5xx to the `502 upstream_error` envelope.
- Run history, one-run detail, and step timelines already proxy Airflow's
  REST API (`orchestrators/airflow.py:_api_request`: buffered
  `urlopen().read()`, basic auth from `AIRFLOW_BASE_URL` /
  `OFFTAKE_AIRFLOW_API_USER`/`OFFTAKE_AIRFLOW_API_PASSWORD`, 10 s timeout).
- Step logs reach the control plane only via the run-finalization snapshot:
  `snapshot_run` copies `/opt/airflow/logs/<dag>/<run>` at run end and
  `webapi._read_step_logs` serves the latest `attempt=*.log` per step from
  `GET /api/runs/{id}/results`. During a run there is no snapshot, so
  `results` and `logs` are `null` and the pane is empty — see proposal.md
  for motivation.
- No streaming exists anywhere in the stack: no SSE/WebSocket endpoints, and
  Airflow's log endpoint (`GET /api/v1/dags/{dag}/dagRuns/{run}/taskInstances
  /{step}/logs/{try}`) is buffered HTTP with `full_content` and continuation
  `token` parameters. Live log viewing must therefore be polling — the spec
  says so explicitly.
- Run detail (`web/src/features/runs/RunDetail.tsx`) already polls the run
  and results endpoints on `RUN_REFRESH_MS` (10 s) while the run is
  non-terminal, deep-links the selected step via `?step=`, and renders
  Compact/Full log modes. Caddy routes `/airflow/*` to the Airflow webserver
  on the same origin.
- Seam dependency: `add-rbac` owns the shared authorization gate for ui-api
  reads; `add-login` owns human sessions. This change only states viewer-level
  access (spec requirement) and plugs into whatever gate lands.

## Goals / Non-Goals

**Goals:**

- One authenticated, size-bounded, poll-friendly contract for step logs.
- Run detail shows live logs without leaving the control plane, with honest
  truncation and error states.
- Zero changes to `GET /api/runs/{id}/results` semantics (spec pins it).

**Non-Goals:**

- Streaming (SSE/ WebSocket) logs — unavailable upstream, out of scope.
- Cross-run log search, log retention, scheduler introspection.
- Re-implementing any part of Airflow's own UI (one demoted external link).
- ETag/cache-header plumbing through the stdlib handler.
- Log access for callers below `viewer`, or any new auth mechanism of its
  own (add-rbac owns the gate).

## Decisions

### D1: Live source is the Airflow REST log proxy, not snapshot files

Serve `/api/runs/{run_id}/logs/{step}` by proxying Airflow's log endpoint
with the existing server-side basic-auth credentials. The snapshot's
`logs/` copy stays untouched as the source for the post-run `results.logs`
map (contract preserved), but it cannot serve live debugging because it only
exists after run finalization.

Alternatives considered: reading the shared Airflow log volume directly
from ui-api (rejected: couples ui-api to Airflow's filesystem layout and
compose volume topology; REST is the established proxy pattern with env,
auth, and error mapping already in place); making `snapshot_run` stream logs
mid-run (rejected: changes DAG code and still can't cover a run that fails
before the snapshot task).

### D2: Since-offset polling, tail-window responses, 512 KiB cap

Contract: `?offset=<bytes>` (default 0); the server serves the window
`[max(offset, end − 512 KiB), end)` of the step's latest-attempt log and
returns `content`, `next_offset=end`, `truncated` (bytes before the window
were omitted). Rationale:

- *Tail window* — the end of a dbt log is where failures are; an oversized
  log shows its newest 512 KiB with a disclosure marker instead of a
  head-truncated view.
- *since-offset over ETag* — ETag/If-None-Match needs response-header
  plumbing through `route_request`'s `(status, payload)` tuple and the
  stdlib handler (and a 304-with-JSON-body story); the offset is plain JSON,
  stateless, testable in-process, and doubles as the resumable cursor.
- *over full-body-every-poll* — re-sending up to 512 KiB every 10 s per
  viewer; offset responses are one append per poll once caught up.
- *over Airflow's continuation `token` pagination* — token semantics vary
  by log handler and couple us to upstream internals; our own cap bounds the
  client regardless. Server-side, the fetch pulls `full_content=true` once
  per poll and slices locally (local-network cost, see Risks).

### D3: One orchestrator helper, three upstream calls per fetch

Per log request the handler: (1) `find_run(run_id)` → 404 envelope outside
the retained lookup window; (2) `list_run_steps(dag_id, run_id)` → 404 when
the step isn't among the run's task instances; (3) fetch
`/dags/{dag}/dagRuns/{run}/taskInstances/{step}/logs/{try_number}` with
`full_content=true`, `Accept: application/json`, extracting `content` from
Airflow's `{content, continuation_token}` body. All three reuse the existing
auth/timeout env and the `route_request` error net (URLError/5xx → 502).

- Upstream "log resource missing" after the step was validated means the
  step has produced no output yet → answer `200` with empty `content`
  (spec), so live polling never flickers through an error.
- Try number: the task instance's reported `try_number` (latest attempt).
  The JSON body shape and the running-task `try_number` off-by-one quirks
  Airflow has shown across versions are verified against the compose stack
  by tests before the pane ships; the spec only pins "most recent attempt".

### D4: UI keeps one log buffer per selected step

`RunDetail` adds per-step client state `{buffer, nextOffset, truncated}`:

- Selection still lives in `?step=` (existing deep-link). Selecting any row
  in the run's step list loads its log — step rows are no longer gated on
  the snapshot's `logs` map keys.
- While `runLive` (existing flag), re-request with `offset=next_offset` on
  `RUN_REFRESH_MS`: `truncated` → replace the buffer and show the marker;
  otherwise append `content` (empty → no-op). Terminal runs fetch once.
- Buffer/offset/marker reset on step or run change.
- `resultsState` and the `results.logs` field stay as they are (API
  contract; the lineage overlay also consumes results) — the pane simply
  sources the new endpoint instead.
- Errors: 404 → empty state via `errorStatus` (matches `useApi`
  conventions), 502 → `ErrorNotice` with retry — consistent with the rest
  of the screen.

### D5: Advanced scheduler link is a plain same-origin anchor

Run detail renders exactly one escape hatch:
`<a href="/airflow/dags/{run.job}/grid?dag_run_id={run_id}" target="_blank"
rel="noreferrer">` labeled as the advanced/scheduler view (`run.job` is the
dag id — `run_payload` sets `job: dag_id`). Caddy already proxies
`/airflow/*`, so no config change; the anchor is external navigation, not a
router link. Airflow's grid view has known deep-link quirks with
`dag_run_id` (apache/airflow#41406 — the grid link is the reliable one);
verification against the reference stack is a task.

## Risks / Trade-offs

- [Every poll = up to three upstream calls + a full log read] → 10 s
  cadence, 10 s upstream timeout, local-network only, and responses bounded
  at 512 KiB. Acceptable at reference scale; revisit token-based upstream
  pagination only if a real deployment shows pain.
- [Airflow log-endpoint response shape / try-number quirks differ by
  version] → implementation verifies against the compose stack with recorded
  payloads before enabling the pane; the spec pins observable behavior
  ("most recent attempt", envelope shapes), so a fetch-internal adjustment
  needs no spec change.
- [Grid-view deep link may not select the run on some Airflow versions] →
  verify in the reference stack; worst case the link opens the DAG's grid
  view (still the orchestrator's own interface) — the spec's "view of that
  run" scenario is the acceptance check for keeping the `dag_run_id`
  parameter.
- [Two log sources (snapshot map vs live proxy) could drift] →
  `results.logs` is frozen as a contract by the spec; the pane reads only
  the live endpoint, so there is one source of truth on screen.
- [add-rbac has not landed yet] → requirement and route registration assume
  the shared gate; if the gate lands after this change, the route is added
  to its read-path list as part of tasks — no local auth code is invented.
- [`find_run` scans ≤ 500 recent runs per fetch] → same cost profile the
  existing run-detail endpoint already pays; no new asymptotic behavior.

## Migration Plan

Purely additive: new route, new client state, one new anchor. Deploy =
rebuild `ui-api` image and SPA in compose; rollback = revert the commit —
no data, schema, or DAG changes, and the `results` endpoint is untouched
throughout.

## Open Questions

None that affect the specs, approach, or task breakdown. (Log-volume
retention and cross-run search are explicitly out of scope in the proposal.)