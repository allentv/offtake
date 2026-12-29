# Tasks

## 1. Job spec: `approval_exempt`

- [ ] 1.1 Add the optional `approval_exempt` boolean to `Job` in
  `src/offtake/jobspec.py` — allowed-key set, boolean-type validation,
  and the cross-rule rejecting it on non-apply jobs (naming the job) —
  verified by tests: default-off spec validates unchanged, wrong type
  fails, `approval_exempt: true` without `apply: true` fails, and an
  unknown sibling key still fails (strictness preserved).
- [ ] 1.2 Document the field in `docs/job-spec.md` (fields table row,
  validation-rules bullet, migration/back-compat note: version stays 1,
  existing specs validate as-is with applies gated) — verified by the
  doc's field table and validation list matching `parse_job_spec`
  behavior exercised in 1.1.

## 2. Approval records and the trigger path

- [ ] 2.1 Implement the approval-record store per design D2 (JSON file
  per run under `<artifacts-mount>/approvals/`, sanitized run-id path
  segments, atomic temp+rename writes, in-process decide lock,
  create/read/list/decide operations) — verified by unit tests covering
  atomic decide (second concurrent decide loses with 409 semantics),
  path sanitization rejecting traversal, and round-trip of every record
  field.
- [ ] 2.2 Wire the web API trigger path: for a gated apply job,
  `POST /api/jobs/{name}/run` and `POST /api/runs/{run_id}/rerun`
  allocate the run id first, persist the record with the authenticated
  principal as requester, then trigger with that id and return
  `{"run_id", "approval": "pending"}`; non-apply and `approval_exempt`
  triggers return the unchanged `{"run_id"}` shape and no record —
  verified by in-process `route_request` tests for all four cases.
- [ ] 2.3 Flip the `ui-api` artifacts mount in `docker-compose.yml`
  from `:ro` to read-write (comment updated per design D2) — verified by
  `docker compose config` showing the rw mount and the stack still
  serving `GET /api/runs`.

## 3. DAG approval gate

- [ ] 3.1 Extend `TaskDefinition`/`render_dag` so a gated apply job
  renders an `await_approval` sensor task upstream of
  `PROD_STATE_FETCH_TASK`, off the pool, `mode="reschedule"` with a ~60 s
  poke interval; `approval_exempt` and non-apply jobs render exactly as
  today — verified by render tests asserting the chain, the untouched
  `fetch/build/publish` pool + absolute priority weights, unchanged
  `all_success`/`all_done` trigger rules, and no sensor for exempt jobs.
- [ ] 3.2 Implement the sensor's poke logic: create the record on first
  poke when absent (requester `scheduler`), pass when status is
  `approved`, raise `AirflowFailException` (no retries) when
  `rejected`, otherwise keep waiting — verified by unit tests over a
  temp record directory for all four states, plus a test that a gate
  failure propagates through `failed_chain_tasks` so the run snapshots
  as failed without touching publish.
- [ ] 3.3 Verify the composed behavior offline: a rendered apply DAG
  with a pending record never reaches `fetch`, and approving then
  restoring the record lets `fetch` become ready — asserted from the
  task-graph structure and poke results without binding Airflow.

## 4. Approval decision API

- [ ] 4.1 Add routes in `src/offtake/webapi.py`: `GET
  /api/apply-requests[?status=...]` (default `pending`, records whose
  runs no longer exist are dropped) and
  `POST /api/apply-requests/{run_id}/approve|reject` (optional JSON
  `reason` body; `do_POST` learns to read bodies) — verified by
  in-process route tests: list payload shape `{"apply_requests": [...]}`
  per spec, 404 `not_found` for unknown runs, 405 `method_not_allowed`,
  409 `already_decided` on a decided record.
- [ ] 4.2 Consume the `add-rbac` seam on both decision routes: resolve
  the caller's roles fresh per request, require `admin` (403
  `forbidden`), and refuse when requester equals approver among known
  identities (403 `separation_of_duties`, record left pending) —
  verified by tests with the seam's fake principals: non-admin blocked,
  self-approval blocked, distinct admins succeed, scheduler-requester
  approval succeeds.
- [ ] 4.3 Enforce `run_not_awaiting`: approve on a terminal run returns
  409 and leaves the record pending, while reject on the same record
  succeeds and closes it — verified by tests constructing a pending
  record beside a terminal run.
- [ ] 4.4 Emit one audit event per decision through the `add-audit-log`
  hook (actor, action, run id, job, reason, timestamp) — verified by a
  test asserting the hook receives the fields for approve and for reject
  with reason.
- [ ] 4.5 Document the three endpoints, envelopes, and status codes in
  `docs/ui.md`'s endpoint table — verified by the table rows matching
  the routes exercised in 4.1–4.3.

## 5. History overlay and Approvals screen

- [ ] 5.1 Add the chip overlay in `run_payload`/`_runs_list` per design
  D3: record `pending` with a queued/running run → status
  `Pending approval`, record `rejected` → `Cancelled`, `approval`
  exposed on the payload, everything else through the existing
  `chip_for_state` — verified by webapi tests for each overlay branch
  and non-apply runs unaffected.
- [ ] 5.2 Add the `Pending approval` value to `web/src`'s status chip
  mapping per the `app-shell` delta — verified by the vitest chip test
  covering Pending approval and Cancelled-overlay rendering.
- [ ] 5.3 Build the Approvals screen (`/approvals`, Orchestration →
  Approvals) following `react-conventions`: pending table (job, run id,
  requester, requested-at), Approve and Reject-with-reason actions,
  removal from the list on 200, empty and error states, deep-linkable
  route plus the nav entry — verified by Testing Library screen tests
  (renders list, approve fires the API call, reject sends the reason,
  empty state shows, nav highlights Orchestration).
- [ ] 5.4 Document the screen and its route in `docs/ui.md`'s screens
  table — verified by the row matching the shipped route.

## 6. Integration verification

- [ ] 6.1 Stack acceptance per spec scenarios: trigger a sample apply →
  run history shows Pending approval and no dbt output exists; non-admin
  and self-approval attempts return the 403 envelopes; admin approve →
  run enters the pool queue, builds, publishes manifest (existing
  last-writer-wins behavior intact); reject a second request → run
  terminates with Cancelled chip and unchanged prod manifest; a
  scheduled apply pends until approved; an `approval_exempt` job runs
  ungated — verified by curl against `/api/apply-requests` and the UI.
- [ ] 6.2 Run the repo gates once (`uv run pytest`, web `pnpm test` +
  `pnpm build`, plus `openspec validate --change add-prod-apply-approval`)
  and fix anything they surface.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied (`openspec archive`), which syncs the `prod-apply` and
  `app-shell` deltas into the main specs.
- Archive only after `add-settings-nav` has synced: this change's
  `app-shell` nav delta is its superset (Settings entries included),
  so it must apply last.
