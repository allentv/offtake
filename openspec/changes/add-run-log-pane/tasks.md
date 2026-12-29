# Tasks

## 1. Orchestrator log fetch

- [ ] 1.1 Add an authenticated step-log fetch helper in
      `src/offtake/orchestrators/airflow.py` (same env/auth/timeout as
      `_api_request`: `GET /api/v1/dags/{dag}/dagRuns/{run}/taskInstances/
      {step}/logs/{try}` with `full_content=true`, JSON `content` extraction)
      and unit tests with a stubbed `urlopen` asserting the request URL,
      basic-auth header, and content parsing — verify the new tests pass via
      `pytest tests/test_airflow_adapter.py`
- [ ] 1.2 Exercise the helper against the reference compose stack (run a
      sample job, fetch a running step's log and a finished step's log) and
      record in the test fixtures the real Airflow 2.10 payload shape and
      `try_number` semantics — verify both fetches return the step's actual
      output text

## 2. ui-api logs endpoint

- [ ] 2.1 Add `GET /api/runs/{run_id}/logs/{step}` to `webapi._route` with
      offset parsing, the tail-window slice, the 512 KiB cap, and the GET
      method guard; tests cover: complete log within cap, `?offset` returns
      only appended bytes, unchanged offset returns empty `content`,
      oversized log returns the final 512 KiB with `truncated` true, and
      POST answers 405 `method_not_allowed` — verify via
      `pytest tests/test_webapi_logs.py`
- [ ] 2.2 Implement the error paths in the same handler: unknown run and
      step-not-in-run → 404 `not_found` envelope; validated step with no
      output yet (or upstream log-resource missing) → 200 empty `content`;
      upstream unreachable or 5xx → 502 `upstream_error` envelope; tests for
      each path in `tests/test_webapi_logs.py` — verify all pass
- [ ] 2.3 Register the new route in the shared authorization gate's
      read-path list (seam with `add-rbac`, gate minimum `viewer`) and add a
      test asserting a viewer caller reaches the 200 path while a caller
      without viewer is denied with no log content in the response — verify
      the test passes once `add-rbac`'s gate is present

## 3. Run detail log pane

- [ ] 3.1 Wire the log pane in `web/src/features/runs/RunDetail.tsx` to the
      new endpoint: per-selected-step buffer/`nextOffset`/`truncated` state
      reset on step or run change, step rows selectable for every step in
      the run (no longer gated on the snapshot `logs` map); vitest covers
      selecting a step fetches its log and a refresh renders appended lines
      — verify via `cd web && pnpm test`
- [ ] 3.2 Implement the polling lifecycle: refresh with
      `offset=next_offset` on `RUN_REFRESH_MS` only while `runLive`, single
      load once terminal, empty `content` renders an empty state (not an
      error); vitest advances the timer to assert line appearance within one
      interval, no requests after terminal, and the empty state — verify
      via `cd web && pnpm test`
- [ ] 3.3 Add truncation and error states to the pane: `truncated` true
      shows the omission marker (and replaces the buffer), 404 shows the
      empty state via `errorStatus`, 502 shows `ErrorNotice` with retry;
      vitest covers all three — verify via `cd web && pnpm test`
- [ ] 3.4 Add the single advanced/scheduler external anchor on run detail
      (`/airflow/dags/{job}/grid?dag_run_id={run_id}`, `target="_blank"`,
      `rel="noreferrer"`, labeled as the advanced/scheduler view) with a
      vitest asserting exactly one external link and its href — verify via
      `cd web && pnpm test`

## 4. Docs and integration verification

- [ ] 4.1 Update `docs/ui.md`: add the logs endpoint to the endpoint table
      (path, offset parameter, cap/truncation fields, 404/502 envelopes) and
      document run detail's live log pane plus the demoted advanced link;
      keep example payloads in sync with the tests — verify the table
      entries match what `tests/test_webapi_logs.py` asserts
- [ ] 4.2 End-to-end check on the reference stack: trigger a job, open its
      run detail while running and confirm step logs appear within one
      10 s interval; finish and confirm node results, artifact downloads,
      and blast radius all work in-plane; follow the advanced link and
      confirm the run's grid view opens; stop Airflow and confirm run detail
      surfaces the 502 envelope as a retryable notice — verify each
      observable in the browser