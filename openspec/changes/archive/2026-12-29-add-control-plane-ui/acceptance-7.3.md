# 7.3 Stack acceptance — observed output

Record per scenario: the command or interaction and what the stack
actually returned (2026-12-29, `docker compose up -d --build`, SPA bundle
`index-BbFDmg1t.js` era). Freshness was exercised at all three verdicts by
temporarily changing `examples/sample_project/models/example/upstream_events.sql`
(`10 minutes` → `45 minutes` → `3 hours` → restored to `10 minutes`).

## App shell loads at `/`

- `curl -s -o /dev/null -w '%{http_code}' http://localhost:8080/` → `200`
- Browser: left nav (Jobs, Runs, Data sources, Docs), breadcrumb
  `Orchestration / Jobs` with the current-area highlight; deep link
  `http://localhost:8080/runs/<id>` refreshes to the same screen.
- Breadcrumbs link back to their section (`Runs → /runs` verified by
  clicking); the pathless `Orchestration` area stays plain text.

## Jobs list shows nightly with its schedule

- `curl -s http://localhost:8080/api/jobs` →
  `{"name": "nightly", "schedule": "0 3 * * *", …, "environment": "Dev/CI"}`
- Browser: `nightly | 0 3 * * * | 2026-12-30 03:00 | Dev/CI | Success | Run now`,
  `on-demand`/`ship` show `Manual only`.

## Run-now starts a run

- `curl -X POST http://localhost:8080/api/jobs/nightly/run` →
  `{"run_id": "nightly__20261229T052248305239"}`
- `GET /api/runs?job=nightly` → the new run with `state: running`,
  `status: Running`, `trigger: manual`.

## Run detail: steps, logs, node results

- `GET /api/runs/nightly__20261229T052248305239` → steps
  `build/freshness/freshness_report/docs_refresh/snapshot_run`, all `Success`.
- `GET …/results` → 7 nodes with dbt-oss `unique_id`-only shape (labels derive
  from the id; test ids show the name before the hash), `logs` keyed by task
  name (`task_id=` prefix stripped).
- `GET …/artifacts/manifest.json` → `200`; `…/artifacts/evil.json` → `404`.
- Browser: compact log view default (level column, `WARN` short label,
  envelope on row hover), `Full` toggle restores the raw highlighted log.

## Freshness: Pass/Warn/Error + snapshot time + run-outcome consistency

| Fixture interval | Observed row | Run outcome |
|---|---|---|
| `10 minutes` | `Pass`, age `600s` | run `success` |
| `45 minutes` | `Warn`, age `2700s` | run `success` (warning only) |
| `3 hours` | `Error`, age `10800s` | run **`failed`** (raw Airflow agrees: `state: failed`) |

- `GET /api/freshness` → `produced_at` equals the opted-in run's snapshot
  time (`05:47:10.237613` for run `nightly__20261229T054701445647`).
- Warn/error thresholds render from the dbt `criteria` object.
- The failed run's history row shows the `Error` chip; after restoring the
  fixture a final run returned `success` + `Pass` (stack left green).

## API down → error notice with retry

- `docker compose stop ui-api` → `GET /runs` renders
  `Couldn't load data: request failed with status 502` with a `Retry` button
  (no blank screen).
- `docker compose start ui-api` + clicking `Retry` → alert gone, table
  restored (`1–20 of 33 runs`).

## Empty states

- Filter runs by `Queued` (no such runs) →
  `No runs match these filters / Remove a filter chip to see more runs.`
- Freshness with no snapshot (`results: null`) → `No freshness results yet`
  + how results are produced (component-tested; observed in suite).
- Run results snapshot miss → `Node results not captured` empty state,
  not an error (component-tested).

## Known pre-existing gap (out of this change's scenario list)

- `/docs/` returns `404` on a fresh stack: `volumes/docs/` has never been
  populated by any code path (repo history: bootstrap + doc edits only).
  The Caddyfile route itself is byte-identical to the pre-change config.
